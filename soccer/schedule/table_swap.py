"""Move the remaining matches of a broken table to another one (R12).

"From <time> on, table X is out; use table Y." The not-yet-played matches on X from that time
keep their times and go to Y. Each one is a normal single-match schedule change, so it gets the
existing checks: a soft conflict (a team's rest, a team event, a blocked period, a test table,
...) asks the host, per match; a hard one (Y busy, closed, or not accepting the league) refuses
that match. The table swap is all or nothing (SSC-073): it applies only when every remaining
match moves, so no match is ever left behind on X. X's playing times from then on can move to Y
first, so the matches fit Y's availability, or the two tables can swap: from then on each takes
the other's hours, and the two exchange their type, leagues, feature and test settings. Earlier
hours and played matches stay as they were.

Preview and apply are the same code: a preview runs the real moves inside a transaction and
rolls it back, so each match is judged after the ones before it, exactly as applying would.
Every write goes through the audited paths (``change_schedule``, row saves), and the tournament
row is locked first, so an archived tournament refuses.
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections import defaultdict
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction

from core.activity.audit import log_change
from core.archive import TournamentArchived, lock_tournament
from core.calendar.availability import AVAILABLE, UNAVAILABLE, diff, paint
from core.calendar.hours import TournamentHours, tournament_days
from soccer.fixtures.common import actor_context
from soccer.models import FieldAvailability, FieldHoursDay, Match
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule

#: How X's playing times from the cut-over on are treated.
AVAILABILITY_MOVE = "move"  # Y gains them, X loses them (X is out for good)
AVAILABILITY_COPY = "copy"  # Y gains them, X keeps them
AVAILABILITY_SWAP = "swap"  # X and Y exchange their hours from then on and their properties
AVAILABILITY_NONE = "none"  # nothing changes; Y must already be open
AVAILABILITY_MODES = (AVAILABILITY_MOVE, AVAILABILITY_COPY, AVAILABILITY_SWAP, AVAILABILITY_NONE)

#: The settings of a table that a swap exchanges, besides its leagues ("alle Properties, die an
#: den Tisch dranhängen"). The name stays: it is the physical table.
SWAPPED_PROPERTIES = ("table_type", "feature_table", "is_test")

MOVED = "moved"
NEEDS_CONFIRM = "confirm"
REFUSED = "refused"


class TableSwapError(Exception):
    """The request itself is wrong (same table, bad mode, archived), nothing was judged."""


@dataclass
class SwapRow:
    match: Match
    status: str
    messages: list[str] = field(default_factory=list)


@dataclass
class SwapPlan:
    source: object
    target: object
    since: datetime.datetime
    mode: str
    rows: list[SwapRow] = field(default_factory=list)
    availability: list[str] = field(default_factory=list)
    applied: bool = False

    def of(self, status: str) -> list[SwapRow]:
        return [row for row in self.rows if row.status == status]

    @property
    def moved(self) -> list[SwapRow]:
        return self.of(MOVED)

    @property
    def complete(self) -> bool:
        """Every remaining match moves, so the table swap may apply."""
        return all(row.status == MOVED for row in self.rows)


def remaining_matches(tournament, source, since):
    """The matches that would move: scheduled, not a bye, on ``source``, starting at or after
    ``since``. Played, cancelled and forfeited matches stay where they were played."""
    return list(
        Match.objects.filter(
            stage__league__tournament=tournament,
            field=source,
            scheduled_start__gte=since,
            status=Match.Status.SCHEDULED,
            is_bye=False,
        )
        .select_related("stage__league__tournament__schedule_template", "field")
        .order_by("scheduled_start", "stage__order", "sequence", "pk")
    )


def _apply_windows(rows, windows, *, field_obj, day):
    """Turn ``rows`` (one table's windows on ``day``) into ``windows`` row by row, so every
    change is audit-logged."""
    change = diff(rows, windows)
    for row, (starts_at, ends_at) in change.update:
        row.starts_at, row.ends_at = starts_at, ends_at
        row.save()
    for starts_at, ends_at in change.create:
        FieldAvailability(field=field_obj, date=day, starts_at=starts_at, ends_at=ends_at).save()
    for row in change.delete:
        row.delete()


def transfer_availability(source, target, since, mode, tz) -> list[str]:
    """Give ``target`` the playing times ``source`` has from ``since`` on, and (``move``) take
    them from ``source``. Returns lines describing what changed."""
    if mode == AVAILABILITY_NONE:
        return []
    local = since.astimezone(tz)
    cut = local.time().replace(second=0, microsecond=0)
    hours = TournamentHours(source.tournament, [source, target])
    source_rows = list(FieldAvailability.objects.filter(field=source, date__gte=local.date()))
    target_rows = list(FieldAvailability.objects.filter(field=target, date__gte=local.date()))
    by_day: dict[datetime.date, list] = {}
    for row in source_rows:
        by_day.setdefault(row.date, []).append(row)
    # Defaults are real hours too, even when no availability row has been written yet.
    days = set(tournament_days(source.tournament)) | hours.decided_days(source)
    notes = []
    for day in sorted(day for day in days if day >= local.date()):
        day_start = cut if day == local.date() else datetime.time.min
        pieces = [
            (max(start, day_start), end)
            for start, end in hours.windows(source, day)
            if end > day_start
        ]
        if pieces:
            mine = [row for row in target_rows if row.date == day]
            windows = hours.windows(target, day)
            for start, end in pieces:
                windows = paint(windows, start=start, end=end, mode=AVAILABLE)
            FieldHoursDay.objects.get_or_create(field=target, date=day)
            _apply_windows(mine, windows, field_obj=target, day=day)
        if mode == AVAILABILITY_MOVE:
            rows = by_day.get(day, [])
            kept = paint(
                hours.windows(source, day),
                start=day_start,
                end=datetime.time.max,
                mode=UNAVAILABLE,
            )
            # An empty decided day stays closed instead of falling back to live defaults.
            FieldHoursDay.objects.get_or_create(field=source, date=day)
            _apply_windows(rows, kept, field_obj=source, day=day)
        if not pieces:
            continue
        notes.append(
            f"{day:%a %d %b}: " + ", ".join(f"{s:%H:%M}-{e:%H:%M}" for s, e in sorted(pieces))
        )
    verb = "moved to" if mode == AVAILABILITY_MOVE else "copied to"
    return [f"Hours {verb} {target.name}: " + "; ".join(notes)] if notes else []


def _later(windows, day_start):
    """The parts of ``windows`` from ``day_start`` on."""
    return [(max(start, day_start), end) for start, end in windows if end > day_start]


def _span(windows) -> str:
    return ", ".join(f"{s:%H:%M}-{e:%H:%M}" for s, e in windows) or "closed"


def swap_tables(source, target, since, tz) -> list[str]:
    """From ``since`` on, ``source`` takes ``target``'s hours and ``target`` takes
    ``source``'s; then the two exchange their leagues and ``SWAPPED_PROPERTIES``. Hours before
    ``since`` stay: when the leagues differ, a day whose hours still follow the leagues'
    defaults is written down first, so the exchange does not change it. Returns lines
    describing what changed."""
    tournament = source.tournament
    local = since.astimezone(tz)
    cut = local.time().replace(second=0, microsecond=0)
    pair = (source, target)
    hours = TournamentHours(tournament, list(pair))
    same_leagues = hours.league_ids(source) == hours.league_ids(target)
    rows: dict[int, dict] = {f.pk: defaultdict(list) for f in pair}
    for row in FieldAvailability.objects.filter(field__in=pair):
        rows[row.field_id][row.date].append(row)
    days = set(tournament_days(tournament)) | hours.decided_days(source)
    days |= hours.decided_days(target)
    notes = []
    for day in sorted(days):
        if day < local.date():
            if same_leagues:
                continue
            for f in pair:
                if not hours.decided(f, day):
                    FieldHoursDay.objects.get_or_create(field=f, date=day)
                    _apply_windows([], hours.windows(f, day), field_obj=f, day=day)
            continue
        day_start = cut if day == local.date() else datetime.time.min
        now = {f.pk: hours.windows(f, day) for f in pair}
        later = {pk: _later(windows, day_start) for pk, windows in now.items()}
        if later[source.pk] == later[target.pk] and (
            same_leagues or all(hours.decided(f, day) for f in pair)
        ):
            continue
        for f, other in ((source, target), (target, source)):
            windows = paint(now[f.pk], start=day_start, end=datetime.time.max, mode=UNAVAILABLE)
            for start, end in later[other.pk]:
                windows = paint(windows, start=start, end=end, mode=AVAILABLE)
            FieldHoursDay.objects.get_or_create(field=f, date=day)
            _apply_windows(rows[f.pk][day], windows, field_obj=f, day=day)
        if later[source.pk] != later[target.pk]:
            notes.append(
                f"{day:%a %d %b}: {target.name} {_span(later[source.pk])}, "
                f"{source.name} {_span(later[target.pk])}"
            )
    lines = [f"Hours swapped from {local:%H:%M} on: " + "; ".join(notes)] if notes else []

    changed = [n for n in SWAPPED_PROPERTIES if getattr(source, n) != getattr(target, n)]
    for name in changed:
        theirs = getattr(target, name)
        setattr(target, name, getattr(source, name))
        setattr(source, name, theirs)
    if changed:
        source.save(update_fields=changed)
        target.save(update_fields=changed)
    source_leagues, target_leagues = list(source.leagues.all()), list(target.leagues.all())
    if set(source_leagues) != set(target_leagues):
        source.leagues.set(target_leagues)
        target.leagues.set(source_leagues)
        changed.append("leagues")
    if changed:
        labels = {
            "table_type": "type",
            "feature_table": "feature field",
            "is_test": "test field",
            "leagues": "leagues",
        }
        lines.append(
            f"{source.name} and {target.name} swapped their "
            + ", ".join(labels[n] for n in changed)
            + "."
        )
    return lines


def _move_one(match, target, actor, confirm: bool):
    """``(status, messages)`` for one match: a normal schedule change onto ``target``."""
    change = ScheduleChange(match, match.version, match.scheduled_start, target)
    try:
        change_schedule([change], actor=actor)
        return MOVED, []
    except ScheduleChangeError as exc:
        if exc.needs_confirm and not exc.stale:
            if not confirm:
                return NEEDS_CONFIRM, list(exc.errors)
            try:
                change_schedule([change], actor=actor, confirmed_kinds=exc.confirm_kinds)
                return MOVED, list(exc.errors)
            except ScheduleChangeError as again:
                return REFUSED, list(again.errors)
        return REFUSED, list(exc.errors)


def run_swap(
    tournament,
    source,
    target,
    since,
    *,
    mode=AVAILABILITY_MOVE,
    confirm_pks=(),
    actor=None,
    apply=False,
    allowed=lambda match: True,
    may_change_availability=True,
) -> SwapPlan:
    """Judge (``apply=False``: and roll back) or perform the move of ``source``'s remaining
    matches from ``since`` on to ``target``. ``confirm_pks`` are the matches whose soft
    warnings the host accepted; ``allowed(match)`` limits what this caller may change. It is
    all or nothing: unless every match moves, nothing changes and ``plan.applied`` is False."""
    if source.pk == target.pk:
        raise TableSwapError("Choose two different fields.")
    if source.tournament_id != tournament.pk or target.tournament_id != tournament.pk:
        raise TableSwapError("Both fields must belong to this tournament.")
    if mode not in AVAILABILITY_MODES:
        raise TableSwapError("Unknown way to treat the hours.")
    if since.tzinfo is None:
        raise TableSwapError("The time needs a time zone.")
    if not may_change_availability:
        mode = AVAILABILITY_NONE
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    confirm_pks = set(confirm_pks)
    plan = SwapPlan(source, target, since, mode, applied=apply)
    try:
        with transaction.atomic(), actor_context(actor):
            lock_tournament(tournament.pk)
            if mode == AVAILABILITY_SWAP:
                plan.availability = swap_tables(source, target, since, tz)
            else:
                plan.availability = transfer_availability(source, target, since, mode, tz)
            for match in remaining_matches(tournament, source, since):
                if not allowed(match):
                    plan.rows.append(
                        SwapRow(
                            match,
                            REFUSED,
                            ["You may not change this league's schedule."],
                        )
                    )
                    continue
                status, messages = _move_one(match, target, actor, match.pk in confirm_pks)
                plan.rows.append(SwapRow(match, status, messages))
            if apply and plan.complete and plan.moved:
                log_change(
                    source,
                    action=LogEntry.Action.UPDATE,
                    actor=actor,
                    changes={
                        "table_swap": [
                            "",
                            f"{len(plan.moved)} match(es) moved to {target.name} from "
                            f"{since.astimezone(tz):%Y-%m-%d %H:%M}"
                            + (f"; hours {mode}" if mode != AVAILABILITY_NONE else ""),
                        ]
                    },
                )
            if not apply or not plan.complete:
                plan.applied = False
                transaction.set_rollback(True)
    except TournamentArchived as exc:
        raise TableSwapError(str(exc)) from exc
    return plan


def run_move(
    tournament,
    matches,
    target,
    *,
    confirm_pks=(),
    actor=None,
    apply=False,
    allowed=lambda match: True,
) -> SwapPlan:
    """Judge (``apply=False``: and roll back) or perform the move of the chosen ``matches`` to
    ``target``, keeping their times: "select them and drag them to another column" (P-C12). Each
    is a normal single-match schedule change, judged after the ones before it, like ``run_swap``
    (whose rows and statuses this returns; no playing times change)."""
    if target.tournament_id != tournament.pk:
        raise TableSwapError("The field must belong to this tournament.")
    ids = [m.pk for m in matches]
    confirm_pks = set(confirm_pks)
    first = matches[0] if matches else None
    plan = SwapPlan(
        first.field if first is not None else target,
        target,
        first.scheduled_start if first is not None else datetime.datetime.now(datetime.UTC),
        AVAILABILITY_NONE,
        applied=apply,
    )
    try:
        with transaction.atomic(), actor_context(actor):
            lock_tournament(tournament.pk)
            rows = list(
                Match.objects.filter(
                    pk__in=ids,
                    stage__league__tournament=tournament,
                    status=Match.Status.SCHEDULED,
                    is_bye=False,
                )
                .select_related("stage__league__tournament__schedule_template", "field")
                .order_by("scheduled_start", "stage__order", "sequence", "pk")
            )
            for match in rows:
                if match.field_id == target.pk:
                    continue
                if not allowed(match):
                    plan.rows.append(
                        SwapRow(match, REFUSED, ["You may not change this league's schedule."])
                    )
                    continue
                status, messages = _move_one(match, target, actor, match.pk in confirm_pks)
                plan.rows.append(SwapRow(match, status, messages))
            if not apply:
                transaction.set_rollback(True)
    except TournamentArchived as exc:
        raise TableSwapError(str(exc)) from exc
    return plan
