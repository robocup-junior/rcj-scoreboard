"""Versioned day-of schedule changes using the auto-placer's occupancy rules.

The checks a proposed placement runs through are in ``soccer.schedule.slot_checks``.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.activity.audit import created_changes, log_bulk, log_change
from core.archive import TournamentArchived
from core.i18n.catalogs import ENGLISH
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
from soccer.schedule.report import PlannedPlacement, Unplaced, UnplacedReason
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
    PLAYED_MATCH,
    SOFT_BLOCK,
    TEAM_EVENT_OVERLAP,
    TEAM_OVERLAP,
    TEAM_REST,
    TEST_TABLE,
)

# Amber kinds (one "... anyway" button) and red kinds (the stronger button) a host may confirm.
CONFIRMABLE_KINDS = registry.CONFIRMABLE_KINDS


#: Red kinds a placement is asked about (never refused): every red confirmable kind except PLAYED_MATCH.
RED_ASKED_KINDS = registry.RED_CONFIRMABLE_KINDS - {PLAYED_MATCH}

_UNPLACED_WORDS = {
    UnplacedReason.TEAMS_NOT_RESOLVED: gettext_lazy("teams not resolved"),
    UnplacedReason.NO_VALID_SLOT: gettext_lazy("no valid slot"),
    UnplacedReason.INSUFFICIENT_REFEREES: gettext_lazy("insufficient referees"),
    UnplacedReason.WAITS_FOR_SCHEDULE: gettext_lazy("waits for schedule"),
    UnplacedReason.TEAM_REST: gettext_lazy("team rest"),
    UnplacedReason.TEAM_EVENT: gettext_lazy("calendar item"),
}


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
        raise ScheduleChangeError([_("Select at least one match.")])
    tournament = changes[0].match.stage.league.tournament
    ids = [change.match.pk for change in changes]
    if len(ids) != len(set(ids)):
        raise ScheduleChangeError([_("Select each match only once.")])
    fresh = {
        match.pk: match
        for match in Match.objects.filter(pk__in=ids, stage__league__tournament=tournament)
        .select_related("stage__league__tournament__schedule_template")
        .prefetch_related("match_referees__referee__person")
    }
    # The form chose the field before the tournament lock; read it again under the lock so a
    # field deleted or restricted to other leagues meanwhile is refused, not saved.
    usable = {
        pitch.pk: pitch
        for pitch in Field.objects.filter(
            pk__in={change.field.pk for change in changes},
            tournament=tournament,
            group=Field.Group.SOCCER,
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
            field_errors.append(f"{match.code}: {_('Choose a field in this tournament.')}")
        elif match is None:
            errors.append(_("All matches must belong to this tournament."))
        elif match.version != change.version:
            errors.append(
                _("%(match)s changed since you opened this page. Reload before trying again.")
                % {"match": match.code}
            )
        elif timezone.is_naive(change.start):
            errors.append(_("%(match)s: enter a timezone-aware kickoff.") % {"match": match.code})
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


@dataclass(frozen=True)
class _Hit:
    pk: int
    kind: str
    message: str
    audit_value: str


_AUDIT_KEY = {
    BLOCKED_PERIOD: "confirmed_blocked_period",
    SOFT_BLOCK: "confirmed_soft_block",
    TEAM_REST: "confirmed_team_rest",
    TEST_TABLE: "confirmed_test_table",
    registry.SHORT_NOTICE: "confirmed_short_notice",
    OFF_GRID: "confirmed_off_grid",
    TEAM_EVENT_OVERLAP: "confirmed_team_event",
    PLAYED_MATCH: "confirmed_played_match",
    BEFORE_FEEDERS: "confirmed_before_feeders",
}


def _stored(shown, build, *args, **kwargs):
    """What the audit log keeps of a text the page shows: ``build(...)`` in English."""
    if translation.get_language() == ENGLISH:
        return shown
    with translation.override(ENGLISH):
        return build(*args, **kwargs)


def _team_events_text(placement, state, tz, **parts) -> str:
    return "; ".join(team_event_overlaps(placement, state, tz, **parts))


def _off_five_minutes(local) -> str:
    return _("%(time)s is not on the 5-minute grid") % {"time": f"{local:%H:%M:%S %Z}"}


def _apply_changes(
    changes,
    *,
    persist,
    confirmed_kinds=frozenset(),
    confirm_grid=False,
    accepted_problems=frozenset(),
    check_grid=False,
    check_five_minutes=False,
    state=None,
):
    placements = _fresh_changes(changes)
    owns_state = state is None
    if owns_state:
        state = _build_preload(
            placements[0].match.stage,
            exclude_match_ids=[p.match.pk for p in placements],
            include_all_fields=True,
        )
    tz = zoneinfo.ZoneInfo(placements[0].match.stage.league.tournament.timezone)
    now = timezone.now()
    errors: list[str] = []
    hits: list[_Hit] = []
    flagged: dict[int, list[str]] = {}

    for placement in placements:
        match = placement.match
        pk = match.pk
        if _changes_played_record(placement):
            # Red (W-3): a played match is moved or re-staffed. Never refused; its result stays.
            text = registry.sentence(PLAYED_MATCH)
            hits.append(
                _Hit(
                    pk,
                    PLAYED_MATCH,
                    f"{match.code}: {text}",
                    _stored(text, registry.sentence, PLAYED_MATCH),
                )
            )
        found = placement_problems(placement, state, allow_unconfigured_field=True)
        stored = found
        if any(kind == TEAM_OVERLAP for kind, _error in found):
            stored = _stored(
                found, placement_problems, placement, state, allow_unconfigured_field=True
            )
        for (kind, error), (_kind, stored_error) in zip(found, stored, strict=True):
            if kind is not None and (pk, kind) in accepted_problems:
                # The host accepted this one (a ripple's "leave flagged"): it passes, logged.
                flagged.setdefault(pk, []).append(kind)
            elif kind in RED_ASKED_KINDS:
                hits.append(_Hit(pk, kind, f"{match.code}: {error}", stored_error))
            else:
                errors.append(f"{match.code}: {error}")
        if slot_changes(placement) and (short := rest_shortfalls(placement, state)):
            # A key of the sentence, and what the audit log keeps.
            who = " and ".join(short).lower() + (" teams" if len(short) > 1 else " team")
            hits.append(
                _Hit(
                    pk,
                    TEAM_REST,
                    f"{match.code}: {registry.sentence(TEAM_REST, who=who, minutes=rest_minutes(match))}",
                    who,
                )
            )
        if short_notice(placement, now):
            hits.append(
                _Hit(
                    pk,
                    registry.SHORT_NOTICE,
                    f"{match.code}: {registry.sentence(registry.SHORT_NOTICE, minutes=short_notice_minutes(match))}",
                    str(placement.start),
                )
            )
        if owns_state or len(placements) > 1:
            state.add_placement(placement)
    if errors:
        raise ScheduleChangeError(errors)

    if feeders := _feeder_warnings(placements, state):
        text = registry.sentence(BEFORE_FEEDERS)
        stored_text = _stored(text, registry.sentence, BEFORE_FEEDERS)
        for pk, pairs in feeders.items():
            for codes in sorted(pairs):
                hits.append(_Hit(pk, BEFORE_FEEDERS, f"{codes}: {text}", f"{codes}: {stored_text}"))

    for placement in placements:
        match = placement.match
        pk = match.pk
        if placement.field.is_test and placement.field.pk != match.field_id:
            # Only when the match moves onto the table: a match already there is left alone.
            name = placement.field.name
            hits.append(
                _Hit(
                    pk,
                    TEST_TABLE,
                    f"{match.code}: {registry.sentence(TEST_TABLE, name=name)}",
                    name,
                )
            )
        moves = _moves_or_refields(placement)
        parts = {
            "teams_and_table": moves,
            "referees": moves or _staffing_changes(placement),
        }
        if what := _team_events_text(placement, state, tz, **parts):
            hits.append(
                _Hit(
                    pk,
                    TEAM_EVENT_OVERLAP,
                    f"{match.code}: {registry.sentence(TEAM_EVENT_OVERLAP, what=what)}",
                    _stored(what, _team_events_text, placement, state, tz, **parts),
                )
            )
        if slot_changes(placement) and (overlaps := blocked_overlaps(placement, state)):
            label = ", ".join(_block_label(b, tz) for b in overlaps)
            hits.append(
                _Hit(
                    pk,
                    BLOCKED_PERIOD,
                    f"{match.code}: {registry.sentence(BLOCKED_PERIOD, label=label)}",
                    label,
                )
            )
        if moves and (soft := soft_blocked_overlaps(placement, state)):
            label = ", ".join(_block_label(b, tz) for b in soft)
            hits.append(
                _Hit(
                    pk,
                    SOFT_BLOCK,
                    f"{match.code}: {registry.sentence(SOFT_BLOCK, label=label)}",
                    label,
                )
            )
        grid_label = off_grid_label(placement, state) if check_grid else None
        stored_label = _stored(grid_label, off_grid_label, placement, state) if grid_label else ""
        if not grid_label and check_five_minutes and placement.start != match.scheduled_start:
            local = placement.start.astimezone(tz)
            if not is_five_minute_mark(local):
                grid_label = _off_five_minutes(local)
                stored_label = _stored(grid_label, _off_five_minutes, local)
        if grid_label:
            hits.append(_Hit(pk, OFF_GRID, f"{match.code}: {grid_label}.", stored_label))

    # ``confirmed_kinds`` accepts the warning kinds the host saw; ``accepted_problems`` only
    # the named ``(match pk, kind)`` pairs.
    def _is_accepted(hit: _Hit) -> bool:
        if hit.kind == OFF_GRID:
            return confirm_grid or OFF_GRID in confirmed_kinds
        if hit.kind in RED_ASKED_KINDS:
            return hit.kind in confirmed_kinds
        return hit.kind in confirmed_kinds or (hit.pk, hit.kind) in accepted_problems

    if open_hits := [h for h in hits if not _is_accepted(h)]:
        open_red: dict[int, set[str]] = {}
        for h in open_hits:
            if h.kind in RED_ASKED_KINDS:
                open_red.setdefault(h.pk, set()).add(h.message)

        def _messages(kind, *, by_pk_sorted=False):
            matched = [h for h in open_hits if h.kind == kind]
            if by_pk_sorted:
                matched = sorted(matched, key=lambda h: h.pk)
            return [h.message for h in matched]

        warnings = (
            _messages(PLAYED_MATCH, by_pk_sorted=True)
            + [line for lines in open_red.values() for line in sorted(lines)]
            + _messages(BLOCKED_PERIOD)
            + _messages(SOFT_BLOCK)
            + _messages(TEAM_REST)
            + _messages(TEST_TABLE)
            + _messages(registry.SHORT_NOTICE, by_pk_sorted=True)
            + _messages(OFF_GRID)
            + _messages(TEAM_EVENT_OVERLAP)
            + sorted({h.message for h in open_hits if h.kind == BEFORE_FEEDERS})
        )
        shown = {h.kind for h in open_hits}
        # Carry what was confirmed before as well, so confirming again does not re-ask it.
        raise ScheduleChangeError(
            warnings,
            needs_confirm=True,
            confirm_kinds=shown | (set(confirmed_kinds) & CONFIRMABLE_KINDS),
            level=registry.level_of(shown),
        )
    if persist:
        hits_by_pk: dict[int, list[_Hit]] = {}
        for h in hits:
            hits_by_pk.setdefault(h.pk, []).append(h)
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
                    [_("%(match)s changed. Reload before trying again.") % {"match": match.code}],
                    stale=True,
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
            match_hits = hits_by_pk.get(match.pk, ())
            slot_change = {}
            for kind, audit_key in _AUDIT_KEY.items():
                vals = [h.audit_value for h in match_hits if h.kind == kind]
                if vals:
                    slot_change[audit_key] = [
                        "",
                        " ".join(sorted(vals)) if kind == BEFORE_FEEDERS else vals[0],
                    ]
            if team_lines := [h.audit_value for h in match_hits if h.kind == TEAM_OVERLAP]:
                slot_change["confirmed_team_overlap"] = ["", " ".join(team_lines)]
            if other_red := sorted(
                {h.kind for h in match_hits if h.kind in RED_ASKED_KINDS and h.kind != TEAM_OVERLAP}
            ):
                slot_change["confirmed_red"] = ["", ", ".join(other_red)]
            if match.pk in flagged:
                slot_change["accepted_problems"] = ["", ", ".join(sorted(set(flagged[match.pk])))]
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
            [_("A match this change was checked against has changed. Reload and preview again.")],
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
        raise ScheduleChangeError([_("Select at least one match.")])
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
            raise ScheduleChangeError([_("Match changed. Reload before trying again.")], stale=True)
        if match.status != Match.Status.SCHEDULED or match.is_bye:
            raise ScheduleChangeError([_("Only scheduled, non-bye matches can be auto-resolved.")])
        template = match.stage.league.tournament.schedule_template
        if not template.autoplace_enabled:
            raise ScheduleChangeError(
                [_("Automatic scheduling is disabled in tournament schedule settings.")]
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
                    [_("No automatic scheduling found: %(reason)s.") % {"reason": waits}]
                )
            not_before = _dependency_floor(match, _stage_team_ends(match.stage))
        state = _build_preload(match.stage, exclude_match_ids=[match.pk])
        result = _attempt_match(match, state, count, not_before=not_before)
        if isinstance(result, Unplaced):
            raise ScheduleChangeError(
                [
                    _("No automatic scheduling found: %(reason)s.")
                    % {"reason": _UNPLACED_WORDS[result.reason]}
                ]
            )
        change = ScheduleChange(
            match,
            version,
            result.start,
            result.field,
            [ref for ref, _role in result.assignments],
            pin_referees=False,
        )
        try:
            return _apply_changes([change], persist=True, confirmed_kinds=confirmed_kinds)
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                exc.proposed_placement = result
            raise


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
        raise ScheduleChangeError([_("Pick two different matches to swap.")])
    if a.stage.league.tournament_id != b.stage.league.tournament_id:
        raise ScheduleChangeError([_("Both matches must be in the same tournament.")])
    for match in (a, b):
        if match.scheduled_start is None or match.field_id is None:
            raise ScheduleChangeError(
                [
                    _("%(match)s has no slot yet, so there is nothing to swap.")
                    % {"match": match.code}
                ]
            )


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
    swap_match_slots_check(a, b)
    return change_schedule(
        swap_changes(a, b),
        actor=actor,
        persist=persist,
        confirmed_kinds=confirmed_kinds,
        accepted_problems=accepted_problems,
    )
