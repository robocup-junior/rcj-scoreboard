"""Drag and drop on the tournament calendar: the marks it paints and the verdict on a drop.

Both use the placement check every schedule change goes through (``soccer.schedule.slot_checks``),
so the calendar never has a second opinion about a slot.

Two levels, and nothing refused that is a schedule decision. A slot is *amber* when only a warning
stands in the way (short rest, a blocked or soft-blocked time, an event). It is *red* when the
clash is a hard one: the same team or referee in two places at once, a time outside the table's
hours or the tournament's dates, a table that does not serve the league. Red needs the stronger
confirmation; the write then accepts exactly those problems and the audit entry names them. A slot
a match already occupies is a *swap*. What stays refused: a stale version, a match that is not
scheduled any more, an archived tournament, and two matches on one table at one time.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import F, prefetch_related_objects
from django.utils import timezone

from core.activity.audit import log_updated, updated_changes
from core.archive import lock_tournament
from core.models import tournament_tz
from soccer.fixtures.common import actor_context
from soccer.models import Match, MatchReferee
from soccer.schedule import warnings as registry
from soccer.schedule.changes import (
    ScheduleChangeError,
    _fresh_changes,
    change_state,
    open_question,
)
from soccer.schedule.occupancy import _build_preload, _day_blocks, _grid_for, overlapping
from soccer.schedule.report import PlannedPlacement
from soccer.schedule.slot_checks import check, check_slot
from soccer.schedule.timing import effective_match_duration, match_span

#: The one thing still not confirmable: two matches on one table at one time is a swap.
SWAP_HINT = " Drop the match on the other one to swap their places."

AMBER, RED, SWAP = "amber", "red", "swap"
#: How a mark words what makes a slot amber, in the order it lists them. Anything else is red.
_MARK_WORDS = {
    registry.TEAM_REST: "Rest below the minimum for the {} team",
    registry.BLOCKED_PERIOD: "Blocked: {}",
    registry.SOFT_BLOCK: "Try to avoid: {}",
    registry.TEAM_EVENT_OVERLAP: "Overlaps {}",
}


@dataclass
class Verdict:
    """What a proposed change would need. Nothing is written by computing it."""

    refused: list[str] = field(default_factory=list)  # cannot be confirmed
    hard: list[str] = field(default_factory=list)  # red: the stronger confirmation
    soft: list[str] = field(default_factory=list)  # amber: the plain confirmation
    soft_kinds: frozenset = frozenset()
    accepted: frozenset = frozenset()  # {(match pk, kind)} the strong confirmation accepts
    stale: bool = False


def evaluate(changes, *, confirmed_kinds=frozenset(), swap_hint=True) -> Verdict:
    """The verdict on a change: what is refused, what is red, then what is amber, minus the
    warning kinds already confirmed. ``swap_hint`` adds "drop it on the other one to swap" to
    a clash on the table."""
    try:
        placements = _fresh_changes(changes)
    except ScheduleChangeError as exc:
        return Verdict(refused=list(exc.errors), stale=exc.stale)
    findings = check(placements, change_state(placements))
    red = [f for f in findings if f.kind in registry.RED_CONFIRMABLE_KINDS]
    verdict = Verdict(
        refused=[
            f.line + (SWAP_HINT if swap_hint and f.kind == registry.FIELD_OVERLAP else "")
            for f in findings
            if f.kind not in registry.CONFIRMABLE_KINDS
        ],
        hard=[f.line for f in red],
        accepted=frozenset((f.match.pk, f.kind) for f in red),
    )
    if not verdict.refused and (
        question := open_question(findings, confirmed_kinds, verdict.accepted)
    ):
        verdict.soft, verdict.soft_kinds = question.errors, question.confirm_kinds
    return verdict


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
    tz = tournament_tz(tournament)
    state = _build_preload(match.stage, exclude_match_ids=[match.pk], include_all_fields=True)
    prefetch_related_objects([pitch for pitch, _ in state.eligible_fields], "leagues")
    duration = effective_match_duration(match)
    assignments = [(row.referee, row.role) for row in match.match_referees.all()]
    # The matches holding a table (core.calendar.busy's rule, read once by the preload).
    occupants: dict[int, list] = {}
    for other in state.fixed_matches:
        if other.field_id is not None:
            occupants.setdefault(other.field_id, []).append((*match_span(other), other))
    marks = []
    step = 15
    for day in days:
        day_start = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
        grid = _grid_for(league, day_start, state, _day_blocks(league, day, state.blocks))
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
                    placement = PlannedPlacement(match, start, pitch, assignments)
                    mark = _mark(placement, start + duration, state, occupants, movable_other)
                    if mark:
                        local = start.astimezone(tz)
                        mark.update(
                            table=pitch.pk,
                            day=day.isoformat(),
                            start=local.hour * 60 + local.minute,
                        )
                        marks.append(mark)
    return {"step": step, "duration": int(duration.total_seconds() // 60), "marks": marks}


def _mark(placement, end, state, occupants, movable_other):
    match, start, pitch = placement.match, placement.start, placement.field
    if here := overlapping(start, end, occupants.get(pitch.pk, ())):
        *_, other = max(here, key=lambda span: min(end, span[1]) - max(start, span[0]))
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
    findings = check_slot(placement, state)
    hard = [f.message for f in findings if f.kind not in _MARK_WORDS]
    soft = [
        words.format(detail)
        for kind, words in _MARK_WORDS.items()
        for f in findings
        if f.kind == kind
        for detail in f.details
    ]
    if hard or soft:
        return {"level": RED if hard else AMBER, "reasons": hard + soft, "swap": None}
    return None


def referee_count(match) -> int:
    return len(match.match_referees.all())


def removes_referees_sentence(match, count: int, tz=None) -> str:
    """What unplacing takes away, for the confirmation: the time, the table and the referees."""
    parts = []
    if match.scheduled_start is not None:
        start = match.scheduled_start.astimezone(tz) if tz else match.scheduled_start
        parts.append(f"its time ({start:%a %H:%M %Z})")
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

    One audited write under the tournament lock (an archived tournament refuses, a
    stale version refuses). Raises ``ScheduleChangeError``. The assignments go with the slot,
    as in the auto-placer's clear: a referee needs a time to be assigned at.

    The referees go only after the user was told how many. The caller
    passes that number as ``confirmed_referees``; if the count under the lock is another one (or
    none was passed for a match that has referees) nothing is written and the answer is stale.
    A played match is taken off only with ``confirmed_played`` (red; its result stays).
    """
    with transaction.atomic(), actor_context(actor):
        lock_tournament(match.stage.league.tournament_id)
        fresh = Match.objects.filter(pk=match.pk).first()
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
        log_updated(
            [fresh],
            actor=actor,
            changes_for=lambda _m: changes,
            extra={"unplaced": True, "referees_removed": assigned},
        )
        fresh.refresh_from_db()
        return fresh
