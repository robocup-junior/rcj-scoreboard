"""Move the remaining matches of a broken table to another one (R12).

"From <time> on, table X is out; use table Y." The not-yet-played matches on X from that time
keep their times and go to Y. Each one is a normal single-match schedule change, so it gets the
existing checks: a soft conflict (a team's rest, a team event, a blocked period, a test table,
...) asks the host, per match; a hard one (Y busy, closed, or not accepting the league) refuses
that match. The move is all or nothing (SSC-073): it applies only when every remaining
match moves, so no match is ever left behind on X. X's playing times from then on can move to Y
first, so the matches fit Y's availability.

Preview and apply are the same code: a preview runs the real moves inside a transaction and
rolls it back, so each match is judged after the ones before it, exactly as applying would.
Every write goes through the audited paths (``change_schedule``, row saves), and the tournament
row is locked first, so an archived tournament refuses.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.utils.translation import gettext as _

from core.activity.audit import log_change
from core.archive import TournamentArchived, lock_tournament
from core.calendar.availability import AVAILABLE, UNAVAILABLE, paint
from core.calendar.hours import TournamentHours, day_label, tournament_days
from soccer.fixtures.common import actor_context
from soccer.models import FieldAvailability, FieldHoursDay, Match
from soccer.schedule.changes import (
    ScheduleChange,
    ScheduleChangeError,
    _apply_changes,
    _lock_schedule,
)
from soccer.schedule.occupancy import _build_preload

#: How X's playing times from the cut-over on are treated.
AVAILABILITY_MOVE = "move"  # Y gains them, X loses them (X is out for good)
AVAILABILITY_COPY = "copy"  # Y gains them, X keeps them
AVAILABILITY_NONE = "none"  # nothing changes; Y must already be open
AVAILABILITY_MODES = (AVAILABILITY_MOVE, AVAILABILITY_COPY, AVAILABILITY_NONE)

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
        """Every remaining match moves, so the move may apply."""
        return all(row.status == MOVED for row in self.rows)


def _scheduled_matches(tournament, **filters):
    return list(
        Match.objects.filter(
            stage__league__tournament=tournament,
            status=Match.Status.SCHEDULED,
            is_bye=False,
            **filters,
        )
        .select_related("stage__league__tournament__schedule_template", "field")
        .prefetch_related("match_referees__referee__person")
        .order_by("scheduled_start", "stage__order", "sequence", "pk")
    )


def remaining_matches(tournament, source, since):
    """The matches that would move: scheduled, not a bye, on ``source``, starting at or after
    ``since``. Played, cancelled and forfeited matches stay where they were played."""
    return _scheduled_matches(tournament, field=source, scheduled_start__gte=since)


def _apply_windows(rows, windows, *, field_obj, day):
    """Turn ``rows`` (one table's windows on ``day``) into ``windows`` row by row, so every
    change is audit-logged."""
    from core.calendar.availability import apply_day_windows

    apply_day_windows(field_obj, day, rows, windows, model=FieldAvailability)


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
            f"{day_label(day)}: " + ", ".join(f"{s:%H:%M}-{e:%H:%M}" for s, e in sorted(pieces))
        )
    if not notes:
        return []
    text = (
        _("Hours moved to %(field)s: %(hours)s")
        if mode == AVAILABILITY_MOVE
        else _("Hours copied to %(field)s: %(hours)s")
    )
    return [text % {"field": target.name, "hours": "; ".join(notes)}]


def _move_one(match, target, confirm: bool, state):
    """``(status, messages)`` for one match: a normal schedule change onto ``target``."""
    change = ScheduleChange(match, match.version, match.scheduled_start, target)
    removed = state.remove_match(match)
    try:
        placements = _apply_changes([change], persist=True, state=state)
        state.commit_placement(placements[0])
        return MOVED, []
    except ScheduleChangeError as exc:
        if exc.needs_confirm and not exc.stale:
            if not confirm:
                state.restore_match(removed)
                return NEEDS_CONFIRM, list(exc.errors)
            try:
                placements = _apply_changes(
                    [change], persist=True, confirmed_kinds=exc.confirm_kinds, state=state
                )
                state.commit_placement(placements[0])
                return MOVED, list(exc.errors)
            except ScheduleChangeError as again:
                state.restore_match(removed)
                return REFUSED, list(again.errors)
        state.restore_match(removed)
        return REFUSED, list(exc.errors)


def _run_moves(
    tournament,
    plan: SwapPlan,
    load_rows,
    *,
    confirm_pks,
    actor,
    apply: bool,
    allowed,
    all_or_nothing: bool,
    before_move=None,
    on_applied=None,
    skip_on_target: bool = False,
) -> SwapPlan:
    confirm_pks = set(confirm_pks)
    try:
        with transaction.atomic(), actor_context(actor):
            lock_tournament(tournament.pk)
            if before_move is not None:
                before_move()
            rows = load_rows()
            state = None
            if rows:
                _lock_schedule(rows[0].stage)
                state = _build_preload(rows[0].stage, include_all_fields=True)
            for match in rows:
                if skip_on_target and match.field_id == plan.target.pk:
                    continue
                if not allowed(match):
                    plan.rows.append(
                        SwapRow(match, REFUSED, [_("You may not change this league's schedule.")])
                    )
                    continue
                status, messages = _move_one(match, plan.target, match.pk in confirm_pks, state)
                plan.rows.append(SwapRow(match, status, messages))
            if apply and on_applied is not None and (not all_or_nothing or plan.complete):
                on_applied()
            if not apply or (all_or_nothing and not plan.complete):
                plan.applied = False
                transaction.set_rollback(True)
    except TournamentArchived as exc:
        raise TableSwapError(str(exc)) from exc
    return plan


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
        raise TableSwapError(_("Choose two different fields."))
    if source.tournament_id != tournament.pk or target.tournament_id != tournament.pk:
        raise TableSwapError(_("Both fields must belong to this tournament."))
    if mode not in AVAILABILITY_MODES:
        raise TableSwapError(_("Unknown way to treat the hours."))
    if since.tzinfo is None:
        raise TableSwapError(_("The time needs a time zone."))
    if not may_change_availability:
        mode = AVAILABILITY_NONE
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    plan = SwapPlan(source, target, since, mode, applied=apply)

    def _transfer():
        plan.availability = transfer_availability(source, target, since, mode, tz)

    def _audit():
        if plan.moved:
            log_change(
                source,
                action=LogEntry.Action.UPDATE,
                actor=actor,
                changes={
                    "table_swap": [
                        "",
                        f"{len(plan.moved)} match(es) moved to {target.name} from "
                        f"{since.astimezone(tz):%-d %b %Y %H:%M %Z}"
                        + (f"; hours {mode}" if mode != AVAILABILITY_NONE else ""),
                    ]
                },
            )

    return _run_moves(
        tournament,
        plan,
        lambda: remaining_matches(tournament, source, since),
        confirm_pks=confirm_pks,
        actor=actor,
        apply=apply,
        allowed=allowed,
        all_or_nothing=True,
        before_move=_transfer,
        on_applied=_audit,
    )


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
        raise TableSwapError(_("The field must belong to this tournament."))
    ids = [m.pk for m in matches]
    first = matches[0] if matches else None
    plan = SwapPlan(
        first.field if first is not None else target,
        target,
        first.scheduled_start if first is not None else datetime.datetime.now(datetime.UTC),
        AVAILABILITY_NONE,
        applied=apply,
    )
    return _run_moves(
        tournament,
        plan,
        lambda: _scheduled_matches(tournament, pk__in=ids),
        confirm_pks=confirm_pks,
        actor=actor,
        apply=apply,
        allowed=allowed,
        all_or_nothing=False,
        skip_on_target=True,
    )
