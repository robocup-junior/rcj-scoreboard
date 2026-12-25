"""Move the remaining matches of a broken table to another one.

"From <time> on, table X is out; use table Y." The not-yet-played matches on X from that time
keep their times and go to Y. Each one is a normal single-match schedule change, so it gets the
existing checks: a soft conflict (a team's rest, a team event, a blocked period, a test table,
...) asks the host, per match; a hard one (Y busy, closed, or not accepting the league) refuses
that match. The move is all or nothing: it applies only when every remaining
match moves, so no match is ever left behind on X. X's playing times from then on can move to Y
first, so the matches fit Y's availability.

Preview and apply are the same code: a preview runs the real moves inside a transaction and
rolls it back, so each match is judged after the ones before it, exactly as applying would.
Every write goes through the audited paths (``change_schedule``, row saves), and the tournament
row is locked first, so an archived tournament refuses.
"""

from __future__ import annotations

import datetime
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.db import transaction

from core.activity.audit import log_change
from core.archive import TournamentArchived, lock_tournament
from core.calendar.availability import AVAILABLE, UNAVAILABLE, paint
from core.calendar.hours import TournamentHours, store_windows, tournament_days
from core.models import tournament_tz
from soccer.fixtures.common import actor_context
from soccer.models import Match
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule

MOVED = "moved"
NEEDS_CONFIRM = "confirm"
REFUSED = "refused"


class TableSwapError(Exception):
    """The request itself is wrong (same table, another tournament, archived), nothing was judged."""


@dataclass
class SwapRow:
    match: Match
    status: str
    messages: list[str] = field(default_factory=list)


@dataclass
class SwapPlan:
    rows: list[SwapRow] = field(default_factory=list)
    #: What became of the tables' hours, as lines to show.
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


def _movable(tournament):
    """The matches a table move may take: still to be played, and not a bye."""
    return (
        Match.objects.filter(
            stage__league__tournament=tournament, status=Match.Status.SCHEDULED, is_bye=False
        )
        .with_timing()
        .select_related("field")
        .order_by("scheduled_start", "stage__order", "sequence", "pk")
    )


def remaining_matches(tournament, source, since):
    """The matches that would move: on ``source``, starting at or after ``since``. Played,
    cancelled and forfeited matches stay where they were played."""
    return list(_movable(tournament).filter(field=source, scheduled_start__gte=since))


def _move_hours(source, target, since) -> list[str]:
    """Move the hours ``source`` has from ``since`` on to ``target``. Returns lines describing
    what changed."""
    local = since.astimezone(tournament_tz(source.tournament))
    cut = local.time().replace(second=0, microsecond=0)
    hours = TournamentHours(source.tournament, [source, target])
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
            windows = hours.windows(target, day)
            for start, end in pieces:
                windows = paint(windows, start=start, end=end, mode=AVAILABLE)
            store_windows(target, day, windows)
        kept = paint(
            hours.windows(source, day), start=day_start, end=datetime.time.max, mode=UNAVAILABLE
        )
        # An empty decided day stays closed instead of falling back to live defaults.
        store_windows(source, day, kept)
        if not pieces:
            continue
        notes.append(
            f"{day:%a %-d %b}: " + ", ".join(f"{s:%H:%M}-{e:%H:%M}" for s, e in sorted(pieces))
        )
    return [f"Hours moved to {target.name}: " + "; ".join(notes)] if notes else []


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


@contextmanager
def _judging(plan, tournament, actor):
    """Moves made here stay only when ``plan.applied`` is still set at the end."""
    try:
        with transaction.atomic(), actor_context(actor):
            lock_tournament(tournament.pk)
            yield
            if not plan.applied:
                transaction.set_rollback(True)
    except TournamentArchived as exc:
        raise TableSwapError(str(exc)) from exc


def _judge(plan, matches, target, *, confirm_pks, actor, allowed) -> None:
    """Move each of the ``matches``, one after the other, and note how it went."""
    for match in matches:
        if allowed(match):
            status, messages = _move_one(match, target, actor, match.pk in confirm_pks)
        else:
            status, messages = REFUSED, ["You may not change this league's schedule."]
        plan.rows.append(SwapRow(match, status, messages))


def run_swap(
    tournament,
    source,
    target,
    since,
    *,
    move_hours,
    confirm_pks=(),
    actor=None,
    apply=False,
    allowed=lambda match: True,
) -> SwapPlan:
    """Judge (``apply=False``: and roll back) or perform the move of ``source``'s remaining
    matches from ``since`` on to ``target``, with the table's hours when ``move_hours``.
    ``confirm_pks`` are the matches whose soft warnings the host accepted; ``allowed(match)``
    limits what this caller may change. It is all or nothing: unless every match moves, nothing
    changes and ``plan.applied`` is False."""
    if source.pk == target.pk:
        raise TableSwapError("Choose two different fields.")
    if source.tournament_id != tournament.pk or target.tournament_id != tournament.pk:
        raise TableSwapError("Both fields must belong to this tournament.")
    if since.tzinfo is None:
        raise TableSwapError("The time needs a time zone.")
    plan = SwapPlan(applied=apply)
    with _judging(plan, tournament, actor):
        if move_hours:
            plan.availability = _move_hours(source, target, since)
        matches = remaining_matches(tournament, source, since)
        _judge(plan, matches, target, confirm_pks=confirm_pks, actor=actor, allowed=allowed)
        plan.applied = apply and plan.complete
        if plan.applied and plan.moved:
            local = since.astimezone(tournament_tz(tournament))
            moved = (
                f"{len(plan.moved)} match(es) moved to {target.name} from "
                f"{local:%-d %b %Y %H:%M %Z}" + ("; hours move" if move_hours else "")
            )
            log_change(source, actor=actor, changes={"table_swap": ["", moved]})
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
    ``target``, keeping their times: "select them and drag them to another column". Each is a
    normal single-match schedule change, judged after the ones before it, and those that can
    move do."""
    if target.tournament_id != tournament.pk:
        raise TableSwapError("The field must belong to this tournament.")
    plan = SwapPlan(applied=apply)
    with _judging(plan, tournament, actor):
        rows = _movable(tournament).filter(pk__in=[m.pk for m in matches])
        rows = [match for match in rows if match.field_id != target.pk]
        _judge(plan, rows, target, confirm_pks=confirm_pks, actor=actor, allowed=allowed)
    return plan
