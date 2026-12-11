"""Drag and drop on the tournament calendar: the marks it paints and the writes it makes.

Both use the schedule checks the match form uses (``soccer.schedule.changes`` and
``soccer.schedule.autoplace``), so the calendar never has a second opinion about a slot.

**Two levels, nothing refused (decided 2026-11-04, widened 2026-11-05 by Q3).** A slot is *amber* when only a soft
warning stands in the way (below the minimum rest, a blocked or soft-blocked time, an event for
a team of the match, a table held by an event). It is *red* when the clash is a hard one: the
same team or referee in two places at once, a time outside the table's playing times, a table
that does not serve the league. Red needs the stronger confirmation; the write then accepts exactly those
problems and the audit entry names them. A slot a match already occupies is a *swap*. What
stays refused is what is not a schedule decision: a stale version, a match that is not scheduled
any more, an archived tournament, and two matches on one table at one time (that is a swap). A
table that does not take the league and a time outside the tournament's dates are red now.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F, prefetch_related_objects
from django.utils import timezone

from core.activity.audit import log_bulk, updated_changes
from soccer.fixtures.common import actor_context
from soccer.models import Match, MatchReferee
from soccer.schedule import problems as kinds
from soccer.schedule import warnings as registry
from soccer.schedule.changes import (
    CONFIRMABLE_KINDS,
    ScheduleChange,
    ScheduleChangeError,
    _fresh_changes,
    _lock_schedule,
    change_schedule,
    swap_match_slots,
)
from soccer.schedule.occupancy import _build_preload, _day_blocks, _grid_for
from soccer.schedule.report import PlannedPlacement
from soccer.schedule.slot_checks import (
    _block_label,
    _changes_played_record,
    blocked_overlaps,
    placement_problems,
    rest_shortfalls,
    slot_changes,
    soft_blocked_overlaps,
    team_event_overlaps,
)
from soccer.schedule.timing import effective_match_duration

#: Hard clashes the stronger confirmation accepts.
STRONG_KINDS = frozenset(
    {
        kinds.TEAM_OVERLAP,
        kinds.REFEREE_OVERLAP,
        kinds.OUTSIDE_WINDOW,
        registry.PLAYED_MATCH,
        registry.WRONG_LEAGUE_TABLE,
        registry.OUTSIDE_TOURNAMENT_DATES,
        registry.REFEREE_CONFLICT,
    }
)
#: The one thing still not confirmable: two matches on one table at one time is a swap.
SWAP_HINT = " Drop the match on the other one to swap their places."
TERMINAL = (Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT)

AMBER, RED, SWAP = "amber", "red", "swap"


@dataclass
class Verdict:
    """What a proposed change would need. Nothing is written by computing it."""

    refused: list[str] = field(default_factory=list)  # cannot be confirmed
    hard: list[str] = field(default_factory=list)  # red: the stronger confirmation
    soft: list[str] = field(default_factory=list)  # amber: the plain confirmation
    soft_kinds: frozenset = frozenset()
    accepted: frozenset = frozenset()  # {(match pk, kind)} the strong confirmation accepts
    stale: bool = False

    @property
    def clear(self) -> bool:
        return not (self.refused or self.hard or self.soft)


def hard_problems(changes) -> list[tuple[int, str | None, str]]:
    """``(match pk, kind, message)`` for every hard problem of the changes, each match checked
    in order against the others' new slots (as ``change_schedule`` does). ``kind`` None is a
    problem no confirmation accepts. Raises ``ScheduleChangeError`` for a stale or unknown row."""
    placements = _fresh_changes(changes)
    state = _build_preload(
        placements[0].match.stage,
        exclude_match_ids=[p.match.pk for p in placements],
        include_all_fields=True,
    )
    found = []
    for placement in placements:
        for kind, message in placement_problems(placement, state, allow_unconfigured_field=True):
            found.append((placement.match.pk, kind, f"{placement.match.code}: {message}"))
        if _changes_played_record(placement):
            found.append(
                (
                    placement.match.pk,
                    registry.PLAYED_MATCH,
                    f"{placement.match.code}: {registry.sentence(registry.PLAYED_MATCH)}",
                )
            )
        state.add_placement(placement)
    return found


def evaluate(changes, *, confirmed_kinds=frozenset(), swap_hint=True) -> Verdict:
    """The verdict on a change: hard problems (red), then what the usual dry run still warns
    about once those are accepted (amber), minus the warning kinds already confirmed.
    ``swap_hint`` adds "drop it on the other one to swap" to a clash on the table."""
    verdict = Verdict()
    try:
        hard = hard_problems(changes)
    except ScheduleChangeError as exc:
        verdict.refused, verdict.stale = list(exc.errors), exc.stale
        return verdict
    verdict.refused = [
        message + (SWAP_HINT if swap_hint and kind == kinds.FIELD_OVERLAP else "")
        for _pk, kind, message in hard
        if kind is None or kind not in STRONG_KINDS
    ]
    strong = [(pk, kind, message) for pk, kind, message in hard if kind in STRONG_KINDS]
    verdict.hard = [message for _pk, _kind, message in strong]
    verdict.accepted = frozenset((pk, kind) for pk, kind, _message in strong)
    if verdict.refused:
        return verdict
    try:
        change_schedule(
            changes,
            persist=False,
            confirmed_kinds=confirmed_kinds,
            accepted_problems=verdict.accepted,
            check_grid=True,
        )
    except ScheduleChangeError as exc:
        if exc.needs_confirm:
            verdict.soft = list(exc.errors)
            verdict.soft_kinds = frozenset(exc.confirm_kinds) & CONFIRMABLE_KINDS
        else:
            verdict.refused, verdict.stale = list(exc.errors), exc.stale
    return verdict


def commit(changes, verdict: Verdict, *, actor, confirmed_kinds=frozenset(), swap=None):
    """Write the changes (``swap`` = the two matches, written by ``swap_match_slots``). The
    accepted problems come from the verdict computed on the server, never from the request."""
    kinds_ok = frozenset(confirmed_kinds) & CONFIRMABLE_KINDS
    if swap is not None:
        return swap_match_slots(
            *swap,
            actor=actor,
            confirmed_kinds=kinds_ok,
            accepted_problems=verdict.accepted,
        )
    return change_schedule(
        changes,
        actor=actor,
        confirmed_kinds=kinds_ok,
        accepted_problems=verdict.accepted,
        check_grid=True,
    )


# --- the marks ------------------------------------------------------------------------------


def move_marks(match, days, *, movable_other, minutes_from=480, minutes_to=1080):
    """Every grid slot of the match's league on ``days`` (dates) that is not clear, per table.

    Returns ``{"step": minutes, "duration": minutes, "marks": [...]}``; a mark is
    ``{"table", "day", "start", "level", "reasons", "swap"}`` (``start`` in minutes after
    midnight, ``swap`` the id of the match whose slot it is). ``movable_other(match)`` says
    whether the caller may move the match sitting in a slot (else the slot is red, not a swap).
    Slots are the league's own grid points inside each table's playing times (the whole
    ``minutes_from``-``minutes_to`` span for a table with no times set).
    """
    league = match.stage.league
    tournament = league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    state = _build_preload(match.stage, exclude_match_ids=[match.pk], include_all_fields=True)
    prefetch_related_objects([pitch for pitch, _ in state.eligible_fields], "leagues")
    duration = effective_match_duration(match)
    assignments = [(row.referee, row.role) for row in match.match_referees.all()]
    occupants: dict[int, list] = {}
    for other in (
        Match.objects.filter(
            stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
        )
        .exclude(pk=match.pk)
        .exclude(status__in=TERMINAL)
        .select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
    ):
        if other.field_id is not None:
            occupants.setdefault(other.field_id, []).append(other)
    marks = []
    step = 15
    for day in days:
        day_start = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
        grid = _grid_for(league, day_start, state, _day_blocks(league, day, state))
        if grid is None:
            continue
        step = int(grid.step.total_seconds() // 60)
        for pitch, windows in state.eligible_fields:
            spans = [(o, c) for o, c in windows if o.date() == day]
            if not spans and not windows:
                spans = [
                    (
                        day_start + datetime.timedelta(minutes=minutes_from),
                        day_start + datetime.timedelta(minutes=minutes_to),
                    )
                ]
            for opens, closes in spans:
                last = closes - duration + datetime.timedelta(microseconds=1)
                for start in grid.points(opens, last):
                    mark = _mark(
                        match,
                        start,
                        pitch,
                        assignments,
                        state,
                        occupants,
                        duration,
                        tz,
                        movable_other,
                    )
                    if mark:
                        local = start.astimezone(tz)
                        mark.update(
                            table=pitch.pk,
                            day=day.isoformat(),
                            start=local.hour * 60 + local.minute,
                        )
                        marks.append(mark)
    return {"step": step, "duration": int(duration.total_seconds() // 60), "marks": marks}


def _mark(match, start, pitch, assignments, state, occupants, duration, tz, movable_other):
    end = start + duration
    here = [
        other
        for other in occupants.get(pitch.pk, ())
        if other.scheduled_start < end
        and start < other.scheduled_start + effective_match_duration(other)
    ]
    if here:

        def overlap(other):
            other_end = other.scheduled_start + effective_match_duration(other)
            return min(end, other_end) - max(start, other.scheduled_start)

        other = max(here, key=overlap)
        # An unplaced match has no slot to give back, so it cannot swap: the slot is red.
        if movable_other(other) and match.scheduled_start is not None:
            return {
                "level": SWAP,
                "reasons": [f"Swaps with {other.code}"],
                "swap": other.pk,
            }
        return {
            "level": RED,
            "reasons": [f"{pitch.name} is used by {other.code}, which you may not move"],
            "swap": None,
        }
    placement = PlannedPlacement(match, start, pitch, assignments)
    hard = [m for _k, m in placement_problems(placement, state, allow_unconfigured_field=True)]
    soft = []
    if slot_changes(placement):
        if short := rest_shortfalls(placement, state):
            soft.append(
                f"Rest below the minimum for the {' and '.join(s.lower() for s in short)} team"
            )
        soft += [f"Blocked: {_block_label(b, tz)}" for b in blocked_overlaps(placement, state)]
    soft += [
        f"Try to avoid: {_block_label(b, tz)}" for b in soft_blocked_overlaps(placement, state)
    ]
    soft += [f"Overlaps {what}" for what in team_event_overlaps(placement, state, tz)]
    if hard:
        return {"level": RED, "reasons": hard + soft, "swap": None}
    if soft:
        return {"level": AMBER, "reasons": soft, "swap": None}
    return None


def swap_changes(a, b) -> list[ScheduleChange]:
    """The two changes ``swap_match_slots`` makes: each match takes the other's slot."""
    return [
        ScheduleChange(
            a, a.version, b.scheduled_start, b.field, duration=effective_match_duration(b)
        ),
        ScheduleChange(
            b, b.version, a.scheduled_start, a.field, duration=effective_match_duration(a)
        ),
    ]


def swap_match_slots_check(a, b) -> None:
    """The refusals of ``swap_match_slots`` that need no schedule check (same match, another
    tournament, a match with no slot). Raises ``ScheduleChangeError``."""
    if a.pk == b.pk:
        raise ScheduleChangeError(["Pick two different matches to swap."])
    if a.stage.league.tournament_id != b.stage.league.tournament_id:
        raise ScheduleChangeError(["Both matches must be in the same tournament."])
    for match in (a, b):
        if match.scheduled_start is None or match.field_id is None:
            raise ScheduleChangeError(
                [f"{match.code} has no slot yet, so there is nothing to swap."]
            )


def referee_count(match) -> int:
    return len(match.match_referees.all())


def removes_referees_sentence(match, count: int, tz=None) -> str:
    """What unplacing takes away, for the confirmation: the time, the table and the referees."""
    parts = []
    if match.scheduled_start is not None:
        start = match.scheduled_start.astimezone(tz) if tz else match.scheduled_start
        parts.append(f"its time ({start:%a %H:%M})")
    if match.field_id is not None:
        parts.append(f"its field ({match.field.name})")
    names = "; ".join(
        mr.referee.person.full_name
        for mr in match.match_referees.select_related("referee__person").all()
    )
    parts.append(
        f"{count} referee assignment{'' if count == 1 else 's'}" + (f" ({names})" if names else "")
    )
    return (
        f"Unscheduling {match.code} removes "
        + ", ".join(parts[:-1])
        + (" and " if len(parts) > 1 else "")
        + parts[-1]
        + "."
    )


def unplace_match(match, version, *, actor, confirmed_referees=None, confirmed_played=False):
    """Take a match off the calendar: no start, no table, no referees (a drop back to unplaced).

    One audited write under the tournament and stage locks (an archived tournament refuses, a
    stale version refuses). Raises ``ScheduleChangeError``. The assignments go with the slot,
    as in the auto-placer's clear: a referee needs a time to be assigned at.

    Decision Q5 (2026-11-05): the referees go only after the user was told how many. The caller
    passes that number as ``confirmed_referees``; if the count under the lock is another one (or
    none was passed for a match that has referees) nothing is written and the answer is stale.
    A played match is taken off only with ``confirmed_played`` (red; its result stays).
    """
    with transaction.atomic(), actor_context(actor):
        _lock_schedule(match.stage)
        fresh = Match.objects.select_for_update().filter(pk=match.pk).first()
        if fresh is None or fresh.version != version:
            raise ScheduleChangeError(
                ["This match changed since you loaded the page. Reload."], stale=True
            )
        if fresh.is_played and not confirmed_played:
            raise ScheduleChangeError(
                [f"{fresh.code}: {registry.sentence(registry.PLAYED_MATCH)}"],
                needs_confirm=True,
                confirm_kinds={registry.PLAYED_MATCH},
                level=registry.RED,
            )
        if fresh.status not in (Match.Status.SCHEDULED, Match.Status.COMPLETED):
            raise ScheduleChangeError([f"{fresh.code} is not a scheduled match any more."])
        if fresh.scheduled_start is None and fresh.field_id is None:
            return fresh
        assigned = MatchReferee.objects.filter(match=fresh).count()
        if assigned and assigned != confirmed_referees:
            raise ScheduleChangeError(
                [
                    f"{fresh.code}'s referee assignments changed since you were asked "
                    f"({assigned} now). Reload and try again."
                ],
                stale=True,
            )
        MatchReferee.objects.filter(match=fresh).delete()
        changes = updated_changes(fresh, scheduled_start=None, field=None)
        Match.objects.filter(pk=fresh.pk).update(
            scheduled_start=None, field=None, version=F("version") + 1, updated_at=timezone.now()
        )
        log_bulk(
            [fresh],
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes_for=lambda _m: changes,
            extra={"unplaced": True, "referees_removed": assigned},
        )
        fresh.refresh_from_db()
        return fresh
