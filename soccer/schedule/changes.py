"""Versioned day-of schedule changes using the auto-placer's occupancy rules.

The checks a proposed placement runs through are in ``soccer.schedule.slot_checks``.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone

from core.activity.audit import created_changes, log_bulk, log_change
from core.archive import TournamentArchived
from core.models import Field
from soccer.fixtures.common import actor_context
from soccer.models import Match, MatchReferee, Referee
from soccer.schedule import warnings as registry
from soccer.schedule.autoplace import _attempt_match, _lock_tournament_rows, _validate_inputs
from soccer.schedule.dependencies import (
    _RESULT_ORDERED_STAGE_TYPES,
    _dependency_floor,
    _stage_team_ends,
    _unscheduled_source_matches,
    _waits_for,
)
from soccer.schedule.grid import is_five_minute_mark
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.report import PlannedPlacement, Unplaced
from soccer.schedule.slot_checks import (
    _block_label,
    _changes_played_record,
    _feeder_warnings,
    _moves_or_refields,
    _staffing_changes,
    blocked_overlaps,
    off_grid_label,
    placement_problems,
    rest_shortfalls,
    slot_changes,
    soft_blocked_overlaps,
    team_event_overlaps,
)
from soccer.schedule.timing import (
    effective_match_duration,
    referees_per_match_for,
    short_notice_gap,
)
from soccer.schedule.warnings import (
    BEFORE_FEEDERS,
    BLOCKED_PERIOD,
    OFF_GRID,
    OUTSIDE_TOURNAMENT_DATES,
    OUTSIDE_WINDOW,
    PLAYED_MATCH,
    REFEREE_CONFLICT,
    REFEREE_OVERLAP,
    SOFT_BLOCK,
    TEAM_EVENT_OVERLAP,
    TEAM_OVERLAP,
    TEAM_REST,
    TEST_TABLE,
    WRONG_LEAGUE_TABLE,
)

# Amber kinds (one "... anyway" button) and red kinds (the stronger button) a host may confirm.
CONFIRMABLE_KINDS = registry.CONFIRMABLE_KINDS
# A test table: auto-place never uses one, a host may on purpose (R11).
TEST_TABLE_WARNING = registry.get(TEST_TABLE).detail


#: Red kinds a placement is asked about (never refused): the team clash and, since decision Q3
#: (2026-11-05), what used to be refused. A same-table, same-time clash stays a swap.
RED_ASKED_KINDS = frozenset(
    {
        TEAM_OVERLAP,
        WRONG_LEAGUE_TABLE,
        OUTSIDE_WINDOW,
        OUTSIDE_TOURNAMENT_DATES,
        REFEREE_OVERLAP,
        REFEREE_CONFLICT,
    }
)


class ScheduleChangeError(Exception):
    """``needs_confirm``: only warnings stand in the way; a host may confirm them.

    ``confirm_kinds`` is the set of warning kinds (``TEAM_REST``, ``BLOCKED_PERIOD``,
    ``OFF_GRID``, ``TEAM_OVERLAP``, ``TEAM_EVENT_OVERLAP``, ``SOFT_BLOCK``, ``TEST_TABLE``) the host has now been
    shown or already confirmed. Posting it back with the confirmation accepts exactly those
    kinds, so a kind the host never saw asks again. ``level`` is ``registry.RED`` when a red kind
    is among the open warnings (the host must use the stronger confirmation), else
    ``registry.AMBER``.
    """

    def __init__(
        self,
        errors,
        *,
        stale=False,
        needs_confirm=False,
        confirm_kinds=frozenset(),
        level=None,
        proposed_placement=None,
    ):
        self.errors = errors
        self.stale = stale
        self.needs_confirm = needs_confirm
        self.confirm_kinds = frozenset(confirm_kinds)
        self.level = level
        self.proposed_placement = proposed_placement
        super().__init__(" ".join(errors))


# ``ScheduleChange.duration`` default: leave the match's own slot length as it is.
KEEP_SLOT = object()


@dataclass(frozen=True)
class ScheduleChange:
    match: Match
    version: int
    start: datetime.datetime
    field: Field
    # None preserves existing roles and assignees. An empty list removes them.
    referees: list[Referee] | None = None
    # A new per-match slot length, ``None`` to inherit the league's, or ``KEEP_SLOT``.
    duration: datetime.timedelta | None | object = KEEP_SLOT
    # A new hand-set importance (0 to 1), ``None`` to work it out again, or ``KEEP_SLOT``.
    importance: float | None | object = KEEP_SLOT
    # Referees this change adds are pinned (a hand assignment) unless a machine pick says not.
    pin_referees: bool = True


def _assignments(change, fresh):
    if change.referees is None:
        return [(row.referee, row.role) for row in fresh.match_referees.all()]
    existing = {row.referee_id: row.role for row in fresh.match_referees.all()}
    return [
        (
            ref,
            existing.get(
                ref.pk, MatchReferee.Role.MAIN if index == 0 else MatchReferee.Role.ASSISTANT
            ),
        )
        for index, ref in enumerate(change.referees)
    ]


def _fresh_changes(changes):
    if not changes:
        raise ScheduleChangeError(["Select at least one match."])
    tournament = changes[0].match.stage.league.tournament
    ids = [change.match.pk for change in changes]
    if len(ids) != len(set(ids)):
        raise ScheduleChangeError(["Select each match only once."])
    fresh = {
        match.pk: match
        for match in Match.objects.filter(pk__in=ids, stage__league__tournament=tournament)
        .select_related("stage__league__tournament__schedule_template")
        .prefetch_related("match_referees__referee")
    }
    # The form chose the field before the tournament lock; read it again under the lock so a
    # field deleted or restricted to other leagues meanwhile is refused, not saved.
    usable = {
        pitch.pk: pitch
        for pitch in Field.objects.filter(
            pk__in={change.field.pk for change in changes}, tournament=tournament
        ).prefetch_related("leagues")
    }
    errors = []
    field_errors = []
    placements = []
    for change in changes:
        match = fresh.get(change.match.pk)
        pitch = usable.get(change.field.pk)
        if match is not None and pitch is None:
            # A table of another tournament (or deleted meanwhile): nothing to confirm.
            field_errors.append(f"{match.code}: Choose a field in this tournament.")
        elif match is None:
            errors.append("All matches must belong to this tournament.")
        elif match.version != change.version:
            errors.append(
                f"{match.code} changed since you opened this page. Reload before trying again."
            )
        elif timezone.is_naive(change.start):
            errors.append(f"{match.code}: enter a timezone-aware kickoff.")
        else:
            if change.duration is not KEEP_SLOT:
                # In memory only: every check below sees the new slot; persisted with the move.
                match.previous_duration = match.duration
                match.duration = change.duration
            if change.importance is not KEEP_SLOT:
                match.previous_importance = match.importance_override
                match.importance_override = change.importance
            placements.append(
                PlannedPlacement(
                    match,
                    change.start,
                    pitch,
                    _assignments(change, match),
                    pin_new=change.pin_referees,
                )
            )
    if errors:
        raise ScheduleChangeError(errors, stale=True)
    if field_errors:
        raise ScheduleChangeError(field_errors)
    return placements


def rest_minutes(match) -> int:
    return match.stage.league.tournament.schedule_template.rest_threshold_minutes


def short_notice_minutes(match) -> int:
    return match.stage.league.tournament.schedule_template.short_notice_minutes


def short_notice(placement, now=None) -> bool:
    """The match is created, moved or swapped to start less than the short-notice setting
    (``ScheduleTemplate.short_notice_minutes``) from now.

    A start already in the past is not "short notice": it is a late record, not a surprise
    for the teams.
    """
    threshold = short_notice_gap(placement.match.stage.league)
    if threshold <= datetime.timedelta(0) or not slot_changes(placement):
        return False
    now = now or timezone.now()
    return now <= placement.start < now + threshold


def _apply_changes(
    changes,
    *,
    persist,
    confirmed_kinds=frozenset(),
    confirm_grid=False,
    accepted_problems=frozenset(),
    check_grid=False,
    check_five_minutes=False,
):
    placements = _fresh_changes(changes)
    state = _build_preload(
        placements[0].match.stage,
        exclude_match_ids=[p.match.pk for p in placements],
        include_all_fields=True,
    )
    errors = []
    rest_short = {}
    soon = set()
    now = timezone.now()
    flagged: dict[int, list[str]] = {}
    # Red (W-3): a played match is moved or re-staffed. Never refused; its result stays.
    played = {p.match.pk for p in placements if _changes_played_record(p)}
    # Red: a team in two places at once. Asked about, not refused (M-C4b), unless the red
    # confirmation was posted back for it.
    double_booked: dict[int, list[str]] = {}
    for placement in placements:
        pk = placement.match.pk
        for kind, error in placement_problems(placement, state, allow_unconfigured_field=True):
            if kind is not None and (pk, kind) in accepted_problems:
                # The host accepted this one (a ripple's "leave flagged"): it passes, logged.
                flagged.setdefault(pk, []).append(kind)
            elif kind in RED_ASKED_KINDS:
                double_booked.setdefault(pk, []).append((kind, error))
            else:
                errors.append(f"{placement.match.code}: {error}")
        if slot_changes(placement) and (short := rest_shortfalls(placement, state)):
            rest_short[placement.match.pk] = " and ".join(short).lower() + (
                " teams" if len(short) > 1 else " team"
            )
        if short_notice(placement, now):
            soon.add(pk)
        state.add_placement(placement)
    if errors:
        raise ScheduleChangeError(errors)
    feeder_confirmed = _feeder_warnings(placements, state)
    # Blocked time warns and allows: the host confirms, and the confirmation is logged.
    tz = zoneinfo.ZoneInfo(placements[0].match.stage.league.tournament.timezone)
    confirmed = {}
    rest_confirmed = {}
    grid_confirmed = {}
    event_confirmed = {}
    soft_confirmed = {}
    test_confirmed = {}
    for placement in placements:
        if placement.field.is_test and placement.field.pk != placement.match.field_id:
            # Only when the match moves onto the table: a match already there is left alone.
            test_confirmed[placement.match.pk] = placement.field.name
        # Like the rest question: not asked again for a save that leaves the match where it is
        # (re-staffing a match sitting on an event); a newly added referee is still checked.
        moves = _moves_or_refields(placement)
        if event_overlaps := team_event_overlaps(
            placement,
            state,
            tz,
            teams_and_table=moves,
            referees=moves or _staffing_changes(placement),
        ):
            event_confirmed[placement.match.pk] = "; ".join(event_overlaps)
        # Like the rest question: only asked when the match moves, changes slot length or is placed.
        overlaps = blocked_overlaps(placement, state) if slot_changes(placement) else []
        if overlaps:
            confirmed[placement.match.pk] = ", ".join(_block_label(b, tz) for b in overlaps)
        if (soft := soft_blocked_overlaps(placement, state)) and moves:
            soft_confirmed[placement.match.pk] = ", ".join(_block_label(b, tz) for b in soft)
    for pk, who in rest_short.items():
        rest_confirmed[pk] = who
    if check_grid:
        for placement in placements:
            if label := off_grid_label(placement, state):
                grid_confirmed[placement.match.pk] = label
    if check_five_minutes:
        for placement in placements:
            local = placement.start.astimezone(tz)
            if placement.start != placement.match.scheduled_start and not is_five_minute_mark(
                local
            ):
                grid_confirmed.setdefault(
                    placement.match.pk, f"{local:%H:%M:%S} is not on the 5-minute grid"
                )

    # ``confirmed_kinds`` accepts the warning kinds the host saw; ``accepted_problems`` only
    # the named ``(match pk, kind)`` pairs. A confirmed below-minimum-rest warning never waves a blocked period.
    def _accepted(kind, pk):
        return kind in confirmed_kinds or (pk, kind) in accepted_problems

    open_blocked = {
        pk: label for pk, label in confirmed.items() if not _accepted(BLOCKED_PERIOD, pk)
    }
    open_rest = {pk: who for pk, who in rest_confirmed.items() if not _accepted(TEAM_REST, pk)}
    open_events = {
        pk: what for pk, what in event_confirmed.items() if not _accepted(TEAM_EVENT_OVERLAP, pk)
    }
    open_soft = {pk: label for pk, label in soft_confirmed.items() if not _accepted(SOFT_BLOCK, pk)}
    open_test = {pk: name for pk, name in test_confirmed.items() if not _accepted(TEST_TABLE, pk)}
    open_soon = {pk for pk in soon if not _accepted(registry.SHORT_NOTICE, pk)}
    open_feeders = {
        pk: messages
        for pk, messages in feeder_confirmed.items()
        if not _accepted(BEFORE_FEEDERS, pk)
    }
    open_played = {pk for pk in played if not _accepted(PLAYED_MATCH, pk)}
    open_grid = {} if confirm_grid or OFF_GRID in confirmed_kinds else dict(grid_confirmed)
    open_double = {}
    for pk, found in double_booked.items():
        lines = sorted({msg for kind, msg in found if kind not in confirmed_kinds})
        if lines:
            open_double[pk] = lines
    current_double_kinds = {kind for found in double_booked.values() for kind, _msg in found}
    if (
        open_blocked
        or open_rest
        or open_grid
        or open_double
        or open_events
        or open_soft
        or open_test
        or open_soon
        or open_played
        or open_feeders
    ):
        by_pk = {p.match.pk: p.match for p in placements}
        warnings = (
            [f"{by_pk[pk].code}: {registry.sentence(PLAYED_MATCH)}" for pk in sorted(open_played)]
            + [f"{by_pk[pk].code}: {line}" for pk, lines in open_double.items() for line in lines]
            + [
                f"{by_pk[pk].code}: {registry.sentence(BLOCKED_PERIOD, label=label)}"
                for pk, label in open_blocked.items()
            ]
            + [
                f"{by_pk[pk].code}: {registry.sentence(SOFT_BLOCK, label=label)}"
                for pk, label in open_soft.items()
            ]
            + [
                f"{by_pk[pk].code}: "
                f"{registry.sentence(TEAM_REST, who=who, minutes=rest_minutes(by_pk[pk]))}"
                for pk, who in open_rest.items()
            ]
            + [
                f"{by_pk[pk].code}: {registry.sentence(TEST_TABLE, name=name)}"
                for pk, name in open_test.items()
            ]
            + [
                f"{by_pk[pk].code}: "
                f"{registry.sentence(registry.SHORT_NOTICE, minutes=short_notice_minutes(by_pk[pk]))}"
                for pk in sorted(open_soon)
            ]
            + [f"{by_pk[pk].code}: {label}." for pk, label in open_grid.items()]
            + [
                f"{by_pk[pk].code}: {registry.sentence(TEAM_EVENT_OVERLAP, what=what)}"
                for pk, what in open_events.items()
            ]
            + sorted({message for messages in open_feeders.values() for message in messages})
        )
        shown = {
            kind
            for kind, found in (
                (BLOCKED_PERIOD, open_blocked),
                (TEAM_REST, open_rest),
                (OFF_GRID, open_grid),
                (registry.SHORT_NOTICE, open_soon),
                (TEAM_EVENT_OVERLAP, open_events),
                (SOFT_BLOCK, open_soft),
                (TEST_TABLE, open_test),
                (PLAYED_MATCH, played),
                (BEFORE_FEEDERS, open_feeders),
            )
            if found
        } | current_double_kinds
        # Carry what was confirmed before as well, so confirming again does not re-ask it.
        raise ScheduleChangeError(
            warnings,
            needs_confirm=True,
            confirm_kinds=shown | (set(confirmed_kinds) & CONFIRMABLE_KINDS),
            level=registry.level_of(shown),
        )
    if persist:
        for placement in placements:
            match = placement.match
            # Tournament/match locks serialize schedule writers. CAS also protects
            # against result writers, which deliberately do not take the tournament lock.
            updated = Match.objects.filter(
                pk=match.pk,
                version=match.version,
                status__in=(Match.Status.SCHEDULED, Match.Status.COMPLETED),
            ).update(
                scheduled_start=placement.start,
                field=placement.field,
                duration=match.duration,
                importance_override=match.importance_override,
                version=match.version + 1,
                updated_at=timezone.now(),
            )
            if not updated:
                raise ScheduleChangeError(
                    [f"{match.code} changed. Reload before trying again."], stale=True
                )
            # Preserve assignment IDs and timestamps when only the slot changes.
            before = {row.referee_id: row.role for row in match.match_referees.all()}
            after = {ref.pk: role for ref, role in placement.assignments}
            removed = [ref_id for ref_id, role in before.items() if after.get(ref_id) != role]
            MatchReferee.objects.filter(match=match, referee_id__in=removed).delete()
            # bulk_create skips auditlog's signals; log the new rows like assign_referee does.
            added = MatchReferee.objects.bulk_create(
                [
                    MatchReferee(match=match, referee=ref, role=role, pinned=placement.pin_new)
                    for ref, role in placement.assignments
                    if before.get(ref.pk) != role
                ]
            )
            log_bulk(added, action=LogEntry.Action.CREATE, changes_for=created_changes)
            slot_change = {}
            if match.pk in confirmed:
                slot_change["confirmed_blocked_period"] = ["", confirmed[match.pk]]
            if match.pk in soft_confirmed:
                slot_change["confirmed_soft_block"] = ["", soft_confirmed[match.pk]]
            if match.pk in rest_confirmed:
                slot_change["confirmed_team_rest"] = ["", rest_confirmed[match.pk]]
            if match.pk in soon:
                slot_change["confirmed_short_notice"] = ["", str(placement.start)]
            team_lines = [m for k, m in double_booked.get(match.pk, ()) if k == TEAM_OVERLAP]
            if team_lines:
                slot_change["confirmed_team_overlap"] = ["", " ".join(team_lines)]
            other_red = sorted(
                {k for k, _m in double_booked.get(match.pk, ()) if k != TEAM_OVERLAP}
            )
            if other_red:
                slot_change["confirmed_red"] = ["", ", ".join(other_red)]
            if match.pk in feeder_confirmed:
                slot_change["confirmed_before_feeders"] = [
                    "",
                    " ".join(sorted(feeder_confirmed[match.pk])),
                ]
            if match.pk in flagged:
                slot_change["accepted_problems"] = ["", ", ".join(sorted(set(flagged[match.pk])))]
            if match.pk in played:
                slot_change["confirmed_played_match"] = ["", registry.sentence(PLAYED_MATCH)]
            if match.pk in grid_confirmed:
                slot_change["confirmed_off_grid"] = ["", grid_confirmed[match.pk]]
            if match.pk in event_confirmed:
                slot_change["confirmed_team_event"] = ["", event_confirmed[match.pk]]
            if match.pk in test_confirmed:
                slot_change["confirmed_test_table"] = ["", test_confirmed[match.pk]]
            previous = getattr(match, "previous_duration", match.duration)
            if previous != match.duration:
                slot_change["duration"] = [str(previous), str(match.duration)]
            previous_importance = getattr(match, "previous_importance", match.importance_override)
            if previous_importance != match.importance_override:
                slot_change["importance_override"] = [
                    str(previous_importance),
                    str(match.importance_override),
                ]
            log_change(
                match,
                action=LogEntry.Action.UPDATE,
                changes={
                    "scheduled_start": [str(match.scheduled_start), str(placement.start)],
                    "field": [str(match.field_id), str(placement.field.pk)],
                    **slot_change,
                },
            )
    return placements


def _lock_schedule(stage):
    """``_lock_tournament_rows``, refusing an archive that landed after the view's check."""
    try:
        _lock_tournament_rows(stage)
    except TournamentArchived as exc:
        raise ScheduleChangeError([str(exc)]) from exc


def _check_expected(expected_versions):
    """Under the lock: every match in ``{pk: version}`` is still at that version."""
    if not expected_versions:
        return
    current = dict(
        Match.objects.filter(pk__in=expected_versions).order_by("pk").values_list("pk", "version")
    )
    if any(current.get(pk) != version for pk, version in expected_versions.items()):
        raise ScheduleChangeError(
            ["A match this change was checked against has changed. Reload and preview again."],
            stale=True,
        )


def change_schedule(
    changes,
    *,
    actor=None,
    persist=True,
    confirmed_kinds=frozenset(),
    confirm_grid=False,
    accepted_problems=frozenset(),
    expected_versions=None,
    check_grid=False,
    check_five_minutes=False,
):
    """All selected rows change together, or none do. Preview follows the same checks.

    A warning (blocked period, soft block, team rest, team-event overlap, unaligned slot; red: a
    team in two places at once) is refused (``needs_confirm``) unless its kind is in
    ``confirmed_kinds``, the kinds the host was shown; a warning of another kind asks again. The
    views pass a red kind only when the stronger confirmation was posted. A confirmed placement
    is logged on the match. ``accepted_problems`` is a set of ``(match pk, kind)`` pairs
    (``schedule_problems.TEAM_REST`` or ``BLOCKED_PERIOD``) the host confirmed: those pass, any
    other warning still stops the change. ``expected_versions`` (``{match pk: version}``) names
    other matches the change was checked against (a ripple's flagged ones); one that moved since
    is refused as stale. ``check_grid`` also warns about a changed start that is off its
    league's slot grid; ``check_five_minutes`` about one that is off the 5-minute grid (a shift
    by any number of minutes), which a host may confirm.
    """
    kwargs = {
        "confirmed_kinds": frozenset(confirmed_kinds),
        "confirm_grid": confirm_grid,
        "accepted_problems": frozenset(accepted_problems),
        "check_grid": check_grid,
        "check_five_minutes": check_five_minutes,
    }
    if not persist:
        return _apply_changes(changes, persist=False, **kwargs)
    if not changes:
        raise ScheduleChangeError(["Select at least one match."])
    with transaction.atomic(), actor_context(actor):
        _lock_schedule(changes[0].match.stage)
        _check_expected(expected_versions)
        return _apply_changes(changes, persist=True, **kwargs)


def resolve_match(match, *, version, actor=None, confirmed_kinds=frozenset()):
    """Auto-place exactly this match, preserving all other fixtures and assignments."""
    with transaction.atomic(), actor_context(actor):
        _lock_schedule(match.stage)
        match = Match.objects.select_related("stage__league__tournament__schedule_template").get(
            pk=match.pk
        )
        if match.version != version:
            raise ScheduleChangeError(["Match changed. Reload before trying again."], stale=True)
        if match.status != Match.Status.SCHEDULED or match.is_bye:
            raise ScheduleChangeError(["Only scheduled, non-bye matches can be auto-resolved."])
        template = match.stage.league.tournament.schedule_template
        if not template.autoplace_enabled:
            raise ScheduleChangeError(
                ["Automatic scheduling is disabled in tournament schedule settings."]
            )
        count = referees_per_match_for(match.stage)[0]
        try:
            _validate_inputs(match.stage, count)
        except ValueError as exc:
            raise ScheduleChangeError([str(exc)]) from exc
        not_before = None
        if match.stage.stage_type in _RESULT_ORDERED_STAGE_TYPES:
            unscheduled = (
                Match.objects.filter(
                    stage=match.stage,
                    status=Match.Status.SCHEDULED,
                    scheduled_start__isnull=True,
                    is_bye=False,
                )
                .exclude(pk=match.pk)
                .select_related("stage_round")
            )
            waits = _waits_for(match, unscheduled, _unscheduled_source_matches(match.stage))
            if waits is not None:
                raise ScheduleChangeError(
                    [f"No automatic scheduling found: waits for {waits} to be scheduled."]
                )
            not_before = _dependency_floor(match, _stage_team_ends(match.stage))
        state = _build_preload(match.stage, exclude_match_ids=[match.pk])
        result = _attempt_match(match, state, count, not_before=not_before)
        if isinstance(result, Unplaced):
            raise ScheduleChangeError(
                [f"No automatic scheduling found: {result.reason.value.replace('_', ' ')}."]
            )
        change = ScheduleChange(
            match,
            version,
            result.start,
            result.field,
            [ref for ref, _ in result.assignments],
            pin_referees=False,
        )
        try:
            return _apply_changes([change], persist=True, confirmed_kinds=confirmed_kinds)
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                exc.proposed_placement = result
            raise


def overlapping_matches(placement):
    """Name the fixtures that block a proposed slot for the conflict preview."""
    match, start, pitch = placement.match, placement.start, placement.field
    end = start + effective_match_duration(match)
    team_ids = {match.home_team_id, match.away_team_id} - {None}
    referee_ids = {ref.pk for ref, _ in placement.assignments}
    others = (
        Match.objects.filter(
            stage__league__tournament=match.stage.league.tournament,
            scheduled_start__isnull=False,
            is_bye=False,
        )
        .exclude(pk=match.pk)
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "field",
        )
        .prefetch_related("match_referees")
    )
    collisions = []
    for other in others:
        other_start = other.scheduled_start
        other_end = other_start + effective_match_duration(other)
        overlap = not (end <= other_start or start >= other_end)
        field_collision = other.field_id == pitch.pk and overlap
        people_collision = overlap and (
            bool(team_ids & {other.home_team_id, other.away_team_id})
            or bool(
                referee_ids & {assignment.referee_id for assignment in other.match_referees.all()}
            )
        )
        if field_collision or people_collision:
            collisions.append(other)
    return collisions


def swap_match_slots(
    a,
    b,
    *,
    actor=None,
    confirmed_kinds=frozenset(),
    persist=True,
    accepted_problems=frozenset(),
):
    """Swap the slots (start, field and slot length) of two scheduled matches, as one operation.

    Dropping a match onto another on the calendar swaps them instead of refusing (decided
    2026-11-04). It is one ``change_schedule`` call: both matches move under the tournament lock
    (so an archived tournament refuses), the usual checks run for both (each match is checked
    against the other's old slot as free), both get an audit entry, and a stale version on either
    refuses the whole swap. Referees stay with their matches, as in any reschedule. Nothing is
    published: the working values change, the published snapshots do not
    (``soccer.publish.snapshot``).

    Both matches need a start and a field. ``persist=False`` only checks. Returns the placements.
    ``accepted_problems`` (``{(match pk, kind)}``) lets a host accept the hard clashes the
    calendar's red confirmation named (the same team in two places), as in ``change_schedule``.
    """
    if a.pk == b.pk:
        raise ScheduleChangeError(["Pick two different matches to swap."])
    if a.stage.league.tournament_id != b.stage.league.tournament_id:
        raise ScheduleChangeError(["Both matches must be in the same tournament."])
    for match in (a, b):
        if match.scheduled_start is None or match.field_id is None:
            raise ScheduleChangeError(
                [f"{match.code} has no slot yet, so there is nothing to swap."]
            )
    return change_schedule(
        [
            ScheduleChange(
                a, a.version, b.scheduled_start, b.field, duration=effective_match_duration(b)
            ),
            ScheduleChange(
                b, b.version, a.scheduled_start, a.field, duration=effective_match_duration(a)
            ),
        ],
        actor=actor,
        persist=persist,
        confirmed_kinds=confirmed_kinds,
        accepted_problems=accepted_problems,
    )
