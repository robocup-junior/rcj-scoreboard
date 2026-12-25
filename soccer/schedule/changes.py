"""Versioned schedule changes: what moving matches by hand asks, writes and logs.

``soccer.schedule.slot_checks`` finds what a proposed placement runs into.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core.activity.audit import log_change, log_created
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
from soccer.schedule.occupancy import _build_preload
from soccer.schedule.report import PlannedPlacement, Unplaced
from soccer.schedule.slot_checks import check
from soccer.schedule.timing import effective_match_duration, referees_needed

#: The audit entry's key for a confirmed finding, by kind. The other red kinds share
#: ``confirmed_red``.
_AUDIT_KEYS = {
    registry.PLAYED_MATCH: "confirmed_played_match",
    registry.TEAM_OVERLAP: "confirmed_team_overlap",
    registry.BLOCKED_PERIOD: "confirmed_blocked_period",
    registry.SOFT_BLOCK: "confirmed_soft_block",
    registry.TEAM_REST: "confirmed_team_rest",
    registry.TEST_TABLE: "confirmed_test_table",
    registry.SHORT_NOTICE: "confirmed_short_notice",
    registry.OFF_GRID: "confirmed_off_grid",
    registry.TEAM_EVENT_OVERLAP: "confirmed_team_event",
    registry.BEFORE_FEEDERS: "confirmed_before_feeders",
}
#: The clashes and closed tables: accepted one by one, they are logged as ``accepted_problems``.
_HARD_KINDS = (registry.RED_CONFIRMABLE_KINDS - {registry.PLAYED_MATCH}) | {registry.FIELD_OVERLAP}
#: The order a question lists its findings in: a played match, the hard kinds, then these.
_ASKED_LAST = (
    registry.BLOCKED_PERIOD,
    registry.SOFT_BLOCK,
    registry.TEAM_REST,
    registry.TEST_TABLE,
    registry.SHORT_NOTICE,
    registry.OFF_GRID,
    registry.TEAM_EVENT_OVERLAP,
    registry.BEFORE_FEEDERS,
)


class ScheduleChangeError(Exception):
    """A change that was not made. ``stale``: something changed since the page was loaded.

    ``needs_confirm``: only warnings stand in the way, and a host may confirm them.
    ``confirm_kinds`` are the warning kinds the host has now been shown or already confirmed:
    posted back with the confirmation they accept exactly those, so a kind the host never saw
    asks again. ``level`` is ``registry.RED`` when a red kind is among them (the host must use
    the stronger confirmation), else ``registry.AMBER``.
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
    # Referees this change adds are pinned (a hand assignment) unless a machine pick says not.
    pin_referees: bool = True


def swap_changes(a, b) -> list[ScheduleChange]:
    """The two changes that swap the slots (start, field and slot length) of two matches of a
    tournament. Raises ``ScheduleChangeError`` when there is nothing to swap. Referees stay
    with their matches."""
    if a.pk == b.pk:
        raise ScheduleChangeError(["Pick two different matches to swap."])
    if a.stage.league.tournament_id != b.stage.league.tournament_id:
        raise ScheduleChangeError(["Both matches must be in the same tournament."])
    for match in (a, b):
        if match.scheduled_start is None or match.field_id is None:
            raise ScheduleChangeError(
                [f"{match.code} has no slot yet, so there is nothing to swap."]
            )
    return [
        ScheduleChange(
            match,
            match.version,
            other.scheduled_start,
            other.field,
            duration=effective_match_duration(other),
        )
        for match, other in ((a, b), (b, a))
    ]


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
    tournament = changes[0].match.stage.league.tournament
    ids = [change.match.pk for change in changes]
    if len(ids) != len(set(ids)):
        raise ScheduleChangeError(["Select each match only once."])
    fresh = {
        match.pk: match
        for match in Match.objects.filter(pk__in=ids, stage__league__tournament=tournament)
        .with_timing()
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


def change_state(placements):
    """The occupancy the ``placements`` are checked against: everything but their own matches."""
    return _build_preload(
        placements[0].match.stage,
        exclude_match_ids=[p.match.pk for p in placements],
        include_all_fields=True,
    )


def open_question(
    findings, confirmed_kinds=frozenset(), accepted_problems=frozenset()
) -> ScheduleChangeError | None:
    """What the host still has to confirm of the ``findings``, or ``None``.

    ``confirmed_kinds`` accepts the warning kinds the host was shown, on any match;
    ``accepted_problems`` only the named ``(match pk, kind)`` pairs.
    """
    left = [f for f in findings if (f.match.pk, f.kind) not in accepted_problems]
    asked = [f for f in left if f.kind not in confirmed_kinds]
    if not asked:
        return None
    row = {pk: i for i, pk in enumerate(dict.fromkeys(f.match.pk for f in findings))}
    asked.sort(key=lambda f: (_asked_position(f), row[f.match.pk], f.message))
    # A red kind keeps the stronger button, also once it is confirmed and an amber one is left.
    shown = {f.kind for f in asked} | ({f.kind for f in left} & registry.RED_CONFIRMABLE_KINDS)
    return ScheduleChangeError(
        list(dict.fromkeys(f.line for f in asked)),
        needs_confirm=True,
        # What was confirmed before is carried along, so confirming again does not re-ask it.
        confirm_kinds=shown | (confirmed_kinds & registry.CONFIRMABLE_KINDS),
        level=registry.level_of(shown),
    )


def _asked_position(finding) -> int:
    if finding.kind == registry.PLAYED_MATCH:
        return -2
    return -1 if finding.kind in _HARD_KINDS else _ASKED_LAST.index(finding.kind)


def _apply_changes(changes, confirmed_kinds=frozenset(), accepted_problems=frozenset()):
    placements = _fresh_changes(changes)
    findings = check(placements, change_state(placements))
    refused = [
        f.line
        for f in findings
        if f.kind not in registry.CONFIRMABLE_KINDS
        and (f.match.pk, f.kind) not in accepted_problems
    ]
    if refused:
        raise ScheduleChangeError(refused)
    if question := open_question(findings, confirmed_kinds, accepted_problems):
        raise question
    for placement in placements:
        _write(placement, _audit_notes(placement.match, findings, accepted_problems))
    return placements


def _audit_notes(match, findings, accepted_problems) -> dict[str, list[str]]:
    """What the audit entry of ``match`` says about the warnings that were confirmed."""
    kinds: dict[str, set[str]] = {}
    notes: dict[str, list[str]] = {}
    for finding in findings:
        if finding.match.pk != match.pk:
            continue
        if finding.kind in _HARD_KINDS and (match.pk, finding.kind) in accepted_problems:
            kinds.setdefault("accepted_problems", set()).add(finding.kind)
        elif key := _AUDIT_KEYS.get(finding.kind):
            notes.setdefault(key, []).append(finding.note or finding.message)
        else:
            kinds.setdefault("confirmed_red", set()).add(finding.kind)
    return {key: ["", " ".join(lines)] for key, lines in notes.items()} | {
        key: ["", ", ".join(sorted(found))] for key, found in kinds.items()
    }


def _write(placement, notes) -> None:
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
    log_created(added)
    previous = getattr(match, "previous_duration", match.duration)
    if previous != match.duration:
        notes["duration"] = [str(previous), str(match.duration)]
    log_change(
        match,
        changes={
            "scheduled_start": [str(match.scheduled_start), str(placement.start)],
            "field": [str(match.field_id), str(placement.field.pk)],
            **notes,
        },
    )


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
    confirmed_kinds=frozenset(),
    accepted_problems=frozenset(),
    expected_versions=None,
):
    """Make the ``changes`` together, or none of them, under the tournament lock.

    Raises ``ScheduleChangeError``: stale, refused, or with ``needs_confirm`` when a warning is
    left that neither ``confirmed_kinds`` (the kinds the host was shown; a red one only after
    the stronger confirmation) nor ``accepted_problems`` (``(match pk, kind)`` pairs the host
    left standing) covers. What was confirmed is logged on the match. ``expected_versions``
    (``{match pk: version}``) names the other matches the change was checked against: one that
    changed since makes the change stale. Returns the placements.
    """
    if not changes:
        raise ScheduleChangeError(["Select at least one match."])
    with transaction.atomic(), actor_context(actor):
        _lock_schedule(changes[0].match.stage)
        _check_expected(expected_versions)
        return _apply_changes(changes, frozenset(confirmed_kinds), frozenset(accepted_problems))


def resolve_match(match, *, version, actor=None, confirmed_kinds=frozenset()):
    """Auto-place exactly this match, preserving all other fixtures and assignments."""
    with transaction.atomic(), actor_context(actor):
        _lock_schedule(match.stage)
        match = Match.objects.with_timing().get(pk=match.pk)
        if match.version != version:
            raise ScheduleChangeError(["Match changed. Reload before trying again."], stale=True)
        if match.status != Match.Status.SCHEDULED or match.is_bye:
            raise ScheduleChangeError(["Only scheduled, non-bye matches can be auto-resolved."])
        template = match.stage.league.tournament.schedule_template
        if not template.autoplace_enabled:
            raise ScheduleChangeError(
                ["Automatic scheduling is disabled in tournament schedule settings."]
            )
        try:
            _validate_inputs(match.stage)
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
        result = _attempt_match(match, state, referees_needed(match.stage), not_before=not_before)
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
            return _apply_changes([change], confirmed_kinds)
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                exc.proposed_placement = result
            raise
