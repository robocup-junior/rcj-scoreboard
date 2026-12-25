"""Greedy auto-placement of a stage's unscheduled matches onto fields and referees."""

from __future__ import annotations

import datetime
import logging
from typing import Literal

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from prometheus_client import Histogram

from core.activity.audit import log_created, log_updated, updated_changes
from core.archive import TournamentArchived, lock_tournament
from core.models import PersonAvailability, Stage, User
from soccer.fixtures.common import actor_context
from soccer.importance import ImportanceContext, match_importance
from soccer.models import (
    SOCCER_LEAGUE_APP,
    FieldAvailability,
    FieldHoursDay,
    Match,
    MatchReferee,
    ScheduleTemplate,
)
from soccer.schedule import warnings as registry
from soccer.schedule.breaks import assess, keeps_lunch
from soccer.schedule.dependencies import (
    _RESULT_ORDERED_STAGE_TYPES,
    _dependency_ceiling,
    _dependency_floor,
    _record_team_end,
    _stage_team_ends,
    _unscheduled_source_matches,
    _waits_for,
)
from soccer.schedule.occupancy import (
    SchedulingState,
    _build_preload,
    _day_blocks,
    _day_lunch_windows,
    _day_soft_blocks,
    _earliest_valid_start,
    _grid_for,
    _keeps_lunch,
    _ref_eligible_for_slot,
    lunch_need,
    lunch_overlaps,
    lunch_window,
    soft_overlaps,
    team_busy,
)
from soccer.schedule.report import AutoplaceReport, PlannedPlacement, Unplaced, UnplacedReason
from soccer.schedule.slot_checks import short_notice
from soccer.schedule.timing import effective_match_duration, referees_needed, rest_gap

logger = logging.getLogger(__name__)
AUTOPLACE_DURATION = Histogram(
    "rcj_autoplace_duration_seconds", "Soccer stage auto-placement time, excluding previews."
)


def _steer_for_lunch(match, slot, state, not_before, *, referees=()):
    """Prefer one of the next two grid points over a slot that takes a team's last lunch gap.

    Lunch is soft: with no better slot nearby the original one stands.
    """
    if _keeps_lunch(match, slot[0], state):
        return slot
    probe = slot
    for _ in range(2):
        later = _earliest_slot(
            match,
            state,
            not_before=probe[0] + datetime.timedelta(minutes=1),
            referees=referees,
        )
        if later is None:
            break
        if not_before is not None and later[0] < not_before:
            break
        if _keeps_lunch(match, later[0], state):
            return later
        probe = later
    return slot


def _earliest_slot(match, state: SchedulingState, *, not_before=None, rest=True, referees=()):
    """Earliest ``(start, field)`` across eligible fields, or None.

    A tie goes to the field that comes first in ``state.eligible_fields``: lowest number
    first ("Table 2" before "Table 10"). With ``rest`` a team's matches are widened by the
    league's rest gap, so the match keeps clear of them by that much. ``referees`` are
    retained assignments that must be available; optional new picks do not constrain slots.
    A saved dependent also limits the match's end, with the same gap when ``rest`` is on.
    """
    duration = effective_match_duration(match)
    if any(
        not ref.active or match.stage.league_id not in state.ref_eligible_league_ids.get(ref.pk, ())
        for ref in referees
    ):
        return None
    gap = rest_gap(match.stage.league) if rest else datetime.timedelta(0)
    ceiling = _dependency_ceiling(match, state, rest=rest)
    teams = (match.home_team_id, match.away_team_id)
    team_combined = [
        (ts - gap, te + gap) for tid in teams for ts, te in state.team_occupancy.get(tid, [])
    ]
    # An event has no rest gap around it: the team is simply not there.
    team_combined += [span for tid in teams for span in state.avoid.team.get(tid, [])]
    team_combined += [
        span
        for ref in referees
        for busy in (state.ref_occupancy, state.avoid.ref)
        for span in busy.get(ref.pk, ())
    ]
    candidates = []
    for rank, (pitch, windows) in enumerate(state.eligible_fields):
        if pitch.is_test:
            continue  # a test table is only ever used by hand
        for ref in referees:
            windows = [
                (
                    max(ws, rs).astimezone(ws.tzinfo),
                    min(we, re).astimezone(ws.tzinfo),
                )
                for ws, we in windows
                for rs, re in state.ref_availability.get(ref.pk, ())
                if max(ws, rs) < min(we, re)
            ]
        for ws, we in windows:
            day_blocks = _day_blocks(match.stage.league, ws.date(), state)
            # Soft blocks keep matches out like blocked ones in the first pass but never reach
            # the grid: they do not restart it.
            avoided = [(block.start, block.end) for block in day_blocks]
            if state.avoid.soft:
                avoided += [
                    (block.start, block.end)
                    for block in _day_soft_blocks(match.stage.league, ws.date(), state)
                ]
                # Lunch is a warning event too: matches stay out of it until the second
                # pass, which may use it with the amber note.
                avoided += _day_lunch_windows(match.stage.league, ws.date(), state)
            start = _earliest_valid_start(
                window_start=max(ws, not_before) if not_before is not None else ws,
                window_end=min(we, ceiling - gap) if ceiling is not None else we,
                duration=duration,
                field_occupancy_in_window=state.field_occupancy.get(pitch.id, [])
                + state.avoid.field.get(pitch.id, []),
                team_occupancy_combined=[
                    (ts, te) for ts, te in team_combined if te > ws and ts < we
                ],
                grid=_grid_for(match.stage.league, ws, state, day_blocks),
                blocked=avoided,
            )
            if start is not None:
                candidates.append((start, rank, pitch))
    best = min(candidates, key=lambda c: (c[0], c[1]), default=None)
    return None if best is None else (best[0], best[2])


def match_is_important(match, ctx: ImportanceContext | None = None) -> bool:
    """Matches that decide something get the experienced referees: the one
    importance value of ``soccer.importance`` (knockout, or a league match that can still
    decide who qualifies, unless the host set it by hand)."""
    return match_importance(match, ctx).important


def _pick_referees(match, start, state: SchedulingState, n_referees_per_match):
    """Keep existing roles and fill up to N with eligible referees, fewest matches first.

    The most experienced new pick is MAIN unless an existing assignment already leads.
    """
    duration = effective_match_duration(match)
    kept = [(row.referee, row.role) for row in match.match_referees.all()]
    kept_ids = {ref.pk for ref, _ in kept}
    eligible = [
        ref
        for ref in state.active_referees
        if ref.pk not in kept_ids
        and _ref_eligible_for_slot(ref, match, start, duration, state, avoid_own_events=True)
    ]
    important = match_is_important(match, state.importance_ctx)
    window = lunch_window(match.stage.league, start.date(), state)
    added = (start, start + duration)
    slot = lunch_need(match.stage.league, window) if window is not None else None
    eligible.sort(
        key=lambda r: (
            # A referee who would lose their last lunch gap goes after those who keep it.
            window is not None
            and not keeps_lunch(state.ref_occupancy.get(r.id, []), added, window, slot),
            len(state.ref_occupancy.get(r.id, ())),
            r.experience_level is None,
            # Equal counts: the more experienced referee for a match that matters, the less
            # experienced one for the others, so the experienced are free for the big ones.
            -(r.experience_level or 0) if important else (r.experience_level or 0),
            r.person.last_name,
            r.person.first_name,
            r.id,
        )
    )
    picked = eligible[: max(n_referees_per_match - len(kept), 0)]
    # Most experienced leads (unrated last); ``sorted`` is stable, so ties keep pick order.
    main = (
        None
        if any(role == MatchReferee.Role.MAIN for _, role in kept)
        else min(
            picked,
            key=lambda r: (r.experience_level is None, -(r.experience_level or 0)),
            default=None,
        )
    )
    # The lead is listed first.
    assignments = kept + [
        (ref, MatchReferee.Role.MAIN if ref is main else MatchReferee.Role.ASSISTANT)
        for ref in picked
    ]
    return sorted(assignments, key=lambda assignment: assignment[1] != MatchReferee.Role.MAIN)


def _place_match(placement: PlannedPlacement) -> None:
    match = placement.match
    match.scheduled_start = placement.start
    match.field = placement.field
    match.save(update_fields=["scheduled_start", "field"])
    existing = set(match.match_referees.values_list("referee_id", flat=True))
    rows = MatchReferee.objects.bulk_create(
        [
            MatchReferee(match=match, referee=ref, role=role)
            for ref, role in placement.assignments
            if ref.pk not in existing
        ]
    )
    log_created(rows)


def _event_names_at(match, state, start, pitch) -> list[str]:
    end = start + effective_match_duration(match)
    names = []
    for tid in (match.home_team_id, match.away_team_id):
        names += [n for s, e, n in state.team_events.get(tid, []) if start < e and s < end]
    names += [n for s, e, n in state.field_events.get(pitch.pk, []) if start < e and s < end]
    return list(dict.fromkeys(names))


def _only_fits(match, reason, slot, message, **extra) -> Unplaced:
    """Unplaced, with the one slot it could take if the host accepts what ``message`` says."""
    start, pitch = slot
    return Unplaced(
        match=match,
        reason=reason,
        detail={
            "start_iso": start.isoformat(),
            "field_id": pitch.pk,
            "field_name": pitch.name,
            **extra,
            "message": f"{message} ({start:%H:%M %Z} on {pitch.name})",
        },
    )


def _unplaced_without_slot(match, state, not_before, referees) -> Unplaced:
    """No slot at all: say whether a team event or a table an event holds is the reason."""
    slot = _earliest_slot(match, state.ignoring_events(), not_before=not_before, referees=referees)
    if slot is None:
        return Unplaced(match=match, reason=UnplacedReason.NO_VALID_SLOT)
    names = _event_names_at(match, state, *slot)
    return _only_fits(
        match,
        UnplacedReason.TEAM_EVENT,
        slot,
        f"only fits during a calendar item: {', '.join(names) or 'an unnamed calendar item'}",
        events=names,
    )


def _attempt_match(
    match, state, n_referees_per_match, *, not_before=None
) -> PlannedPlacement | Unplaced:
    """Decide one match without mutating state or the DB.

    ``not_before``: the match may not start earlier (the end of the teams' previous round).
    """
    kept = [row.referee for row in match.match_referees.all()]
    rested_floor = None if not_before is None else not_before + rest_gap(match.stage.league)
    slot = _earliest_slot(match, state, not_before=rested_floor, referees=kept)
    if slot is None:
        without_rest = _earliest_slot(
            match, state, not_before=not_before, rest=False, referees=kept
        )
        if (
            without_rest is None
            and kept
            and _earliest_slot(match, state, not_before=rested_floor) is None
        ):
            # Rest clashes also offers host-confirmed slots that retain an unavailable referee.
            # Keep that offer when rest itself blocks placement, without auto-saving the slot.
            without_rest = _earliest_slot(match, state, not_before=not_before, rest=False)
        if without_rest is None:
            return _unplaced_without_slot(match, state, rested_floor, kept)
        # Only breaking a team's rest would place it: the host chooses.
        return _only_fits(
            match,
            UnplacedReason.TEAM_REST,
            without_rest,
            registry.get(registry.TEAM_REST).only_fits,
            not_before_iso=not_before.isoformat() if not_before else "",
        )
    start, field = _steer_for_lunch(match, slot, state, rested_floor, referees=kept)
    assignments = _pick_referees(match, start, state, n_referees_per_match)
    # A referee may become free after the earliest field slot. Try those finite
    # boundaries rather than giving up or scanning every minute of the event.
    boundaries = sorted(
        {
            boundary
            for intervals in (
                state.ref_availability.values(),
                state.ref_occupancy.values(),
                [[(s, e) for s, e, _name in spans] for spans in state.ref_events.values()],
            )
            for spans in intervals
            for span in spans
            for boundary in span
            if boundary > start
        }
    )
    tried_until = start
    for boundary in boundaries:
        if len(assignments) >= n_referees_per_match:
            break
        if boundary <= tried_until:
            continue  # the search from here ends at the slot already tried
        later = _earliest_slot(
            match,
            state,
            not_before=max(boundary, rested_floor) if rested_floor else boundary,
            referees=kept,
        )
        if later is None:
            break
        later_start, later_field = later
        tried_until = later_start
        later_assignments = _pick_referees(match, later_start, state, n_referees_per_match)
        if len(later_assignments) >= n_referees_per_match:
            start, field, assignments = later_start, later_field, later_assignments
    # The show must go on: with too few free referees the match is still placed with the ones
    # available (``PlannedPlacement.understaffed``), not left unplaced.
    warning_names = [block.name for block in soft_overlaps(match, start, state)]
    warning_names += _event_names_at(match, state, start, field)
    warning_names += [
        name
        for ref, _role in assignments
        for s, e, name in state.ref_events.get(ref.pk, ())
        if start < e and s < start + effective_match_duration(match)
    ]
    return PlannedPlacement(
        match=match,
        start=start,
        field=field,
        assignments=assignments,
        required=n_referees_per_match,
        warnings=tuple(
            f"scheduled in a Try to avoid calendar item: {name}"
            for name in dict.fromkeys(warning_names)
        ),
    )


# Outcomes a soft block may have caused: the second pass tries them again.
_SOFT_RETRY_REASONS = frozenset(
    {
        UnplacedReason.NO_VALID_SLOT,
        UnplacedReason.WAITS_FOR_SCHEDULE,
        UnplacedReason.TEAM_REST,
        UnplacedReason.TEAM_EVENT,
    }
)


def in_scope_match(round_index) -> Q:
    """The ``match__`` filter for a round-limited run (empty when the whole stage)."""
    return Q(match__stage_round__index=round_index) if round_index is not None else Q()


def _fill(stage, n_referees_per_match, mode, persist, round_index=None) -> AutoplaceReport:
    """``round_index``: only the matches of that round of the stage; None means the stage."""
    in_scope = Q(stage_round__index=round_index) if round_index is not None else Q()
    if persist and mode == "reset":
        MatchReferee.objects.filter(
            in_scope_match(round_index),
            match__stage=stage,
            match__status=Match.Status.SCHEDULED,
        ).delete()
        scheduled = Match.objects.filter(in_scope, stage=stage, status=Match.Status.SCHEDULED)
        cleared = list(scheduled.filter(Q(scheduled_start__isnull=False) | Q(field__isnull=False)))
        scheduled.update(
            scheduled_start=None, field=None, version=F("version") + 1, updated_at=timezone.now()
        )
        log_updated(
            cleared,
            changes_for=lambda match: updated_changes(match, scheduled_start=None, field=None),
        )
    state = _build_preload(stage)
    # The whole stage, whatever the round: a round waits for the earlier ones without a time.
    stage_pending = list(
        Match.objects.filter(
            stage=stage, status=Match.Status.SCHEDULED, scheduled_start__isnull=True
        )
        .with_timing()
        .select_related("stage_round", "home_team", "away_team")
        .prefetch_related("match_referees__referee__person")
        .order_by("sequence", "id")
    )
    pending = [
        m
        for m in stage_pending
        if round_index is None or (m.stage_round and m.stage_round.index == round_index)
    ]
    report = AutoplaceReport()
    team_ends = _stage_team_ends(stage)
    # Swiss and knockout stages are ordered by results; round-robin matches are independent.
    ordered = stage.stage_type in _RESULT_ORDERED_STAGE_TYPES
    unscheduled = [m for m in stage_pending if not m.is_bye] if ordered else []
    source_unscheduled = _unscheduled_source_matches(stage) if ordered else []

    def attempt(match, state, floor):
        if ordered:
            others = [m for m in unscheduled if m.pk != match.pk]
            waits = _waits_for(match, others, source_unscheduled)
            if waits is not None:
                return Unplaced(
                    match=match,
                    reason=UnplacedReason.WAITS_FOR_SCHEDULE,
                    detail={"message": f"waits for {waits} to be scheduled"},
                )
        return _attempt_match(match, state, n_referees_per_match, not_before=floor)

    def run_pass(batch, state):
        nonlocal unscheduled
        for match in batch:
            floor = _dependency_floor(match, team_ends) if ordered else None
            outcome = attempt(match, state, floor)
            if isinstance(outcome, Unplaced):
                # Dry runs fire on every confirm-page GET, so log them quietly.
                (logger.warning if persist else logger.debug)(
                    "autoplace.unplaced match=%s reason=%s detail=%s dry_run=%s",
                    match.pk,
                    outcome.reason.value,
                    outcome.detail,
                    not persist,
                )
                report.unplaced.append(outcome)
                continue
            report.event_overlaps += _event_overlaps(match, outcome, state)
            report.event_notes += _event_notes(
                match,
                outcome,
                state,
                None if floor is None else floor + rest_gap(match.stage.league),
            )
            if short_notice(outcome):
                report.short_notice.append(outcome)
            if persist:
                _place_match(outcome)
            state.add_placement(outcome)
            unscheduled = [m for m in unscheduled if m.pk != match.pk]
            if ordered:
                _record_team_end(team_ends, match, outcome.start)
            report.placed.append(outcome)

    run_pass(pending, state)
    if state.avoid_second is not None:
        # Pass 2: what pass 1 could not place may use a soft block, with a warning.
        retry = {u.match.pk for u in report.unplaced if u.reason in _SOFT_RETRY_REASONS}
        if retry:
            report.unplaced = [u for u in report.unplaced if u.match.pk not in retry]
            run_pass([m for m in pending if m.pk in retry], state.second_pass())
    report.lunch_missed = _lunch_missed(report, state)
    used = {ref.pk: ref for placed in report.placed for ref, _ in placed.assignments}
    report.referee_loads = sorted(
        ((str(ref), len(state.ref_occupancy.get(pk, ()))) for pk, ref in used.items()),
        key=lambda item: (-item[1], item[0]),
    )
    return report


def _event_overlaps(match, outcome, state) -> list[str]:
    """The event overlaps a placement accepted (a lunch), in the ripple preview's words: the
    report flags each with the same amber "Overlaps a calendar item"."""
    tz = outcome.start.tzinfo
    return [
        f"{match.code}: "
        + registry.sentence(
            registry.TEAM_EVENT_OVERLAP,
            what=f"Lunch ({s.astimezone(tz):%H:%M}-{e.astimezone(tz):%H:%M %Z})",
        )
        for s, e in lunch_overlaps(match, outcome.start, state)
    ]


def _event_notes(match, outcome, state, not_before) -> list[str]:
    """The event a placement kept the match clear of, if one moved it later."""
    tz = outcome.start.tzinfo
    notes = []
    teams = (match.home_team_id, match.away_team_id)
    if any(state.team_events.get(t) for t in teams) or state.field_events:
        free = _earliest_slot(match, state.ignoring_events(), not_before=not_before)
        if free is not None and free[0] < outcome.start:
            names = _event_names_at(match, state, free[0], free[1])
            if names:
                notes.append(
                    f"{match.code} kept clear of {', '.join(names)} "
                    f"(would have started {free[0].astimezone(tz):%H:%M %Z} on {free[1].name})"
                )
    return notes


def _lunch_missed(report, state) -> list[str]:
    """People in this run's placements left without a free meal slot in their lunch window."""
    seen = {}
    for placed in report.placed:
        league = placed.match.stage.league
        window = lunch_window(league, placed.start.date(), state)
        if window is None:
            continue
        day = placed.start.date()
        people = [
            (("team", match_team.pk), match_team.name, team_busy(state, match_team.pk))
            for match_team in (placed.match.home_team, placed.match.away_team)
            if match_team is not None
        ] + [
            (("referee", ref.pk), str(ref), state.ref_occupancy.get(ref.pk, []))
            for ref, _ in placed.assignments
        ]
        for (kind, pk), name, busy in people:
            seen[(kind, pk, day)] = (name, busy, window, lunch_need(league, window))
    missed = []
    for (_kind, _pk, day), (name, busy, window, slot) in sorted(
        seen.items(), key=lambda item: (item[0][2], item[1][0])
    ):
        # A lunch block shorter than a slot can only ask for the block's own length.
        lunch = assess(busy, window, slot)
        if lunch.has_lunch:
            continue
        how = (
            "lunch is free only outside the window"
            if lunch.level == 2
            else "no free slot at all around lunch"
        )
        missed.append(f"{name} on {day:%a %-d %b}: {how}")
    return missed


def _lock_tournament_rows(stage) -> None:
    """Lock the tournament and its schedule rows; ``TournamentArchived`` if archived."""
    tournament = stage.league.tournament
    # Every schedule mutation shares the tournament lock, including different stages.
    # The archive toggle takes it too: is_archived is re-read on the locked row.
    lock_tournament(tournament.pk)
    for rows in (
        Match.objects.filter(stage__league__tournament=tournament),
        FieldAvailability.objects.filter(field__tournament=tournament),
        FieldHoursDay.objects.filter(field__tournament=tournament),
        PersonAvailability.objects.filter(person__tournament=tournament),
    ):
        # Joined filters must not lock Stage/League ancestors: fixture writers
        # already hold those rows before reading the tournament configuration.
        list(rows.select_for_update(of=("self",)).order_by("pk"))


def _run(stage, mode, persist, actor=None, round_index=None):
    n_referees_per_match = referees_needed(stage)
    log = logger.info if persist else logger.debug
    log(
        "autoplace.start stage=%s tournament=%s mode=%s n_refs=%d actor=%s persist=%s",
        stage.pk,
        stage.league.tournament_id,
        mode,
        n_referees_per_match,
        getattr(actor, "pk", None),
        persist,
    )
    if persist:
        try:
            with transaction.atomic(), actor_context(actor):
                _lock_tournament_rows(stage)
                report = _fill(stage, n_referees_per_match, mode, persist, round_index)
        except TournamentArchived as exc:
            # ValueError is what autoplace's callers already show as a refusal.
            raise ValueError(str(exc)) from exc
    else:
        report = _fill(stage, n_referees_per_match, mode, persist, round_index)
    log(
        "autoplace.end stage=%s placed=%d unplaced=%d persist=%s",
        stage.pk,
        report.placed_count,
        len(report.unplaced),
        persist,
    )
    return report


def _validate_inputs(stage):
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    tournament = stage.league.tournament
    try:
        template = tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {tournament.pk} has no ScheduleTemplate; cannot schedule automatically."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")


def autoplace_stage(
    stage: Stage,
    *,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
    round_index: int | None = None,
) -> AutoplaceReport:
    """Place the stage's unscheduled matches; ``reset`` first clears scheduled ones.

    ``round_index`` limits both to one round of the stage (a Swiss stage plans every round
    ahead; the host may want round 1 only).
    """
    _validate_inputs(stage)
    if mode not in ("fill", "reset"):
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")
    with AUTOPLACE_DURATION.time():
        return _run(stage, mode, persist=True, actor=actor, round_index=round_index)


def predict_autoplace(stage: Stage, *, round_index: int | None = None) -> AutoplaceReport:
    """Dry run of ``autoplace_stage(mode="fill")``: no writes, locks or audit entries."""
    _validate_inputs(stage)
    return _run(stage, "fill", persist=False, round_index=round_index)
