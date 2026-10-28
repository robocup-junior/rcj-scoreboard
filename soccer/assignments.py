"""Manual referee assignment: hard structural guards only; ``clean()`` rules become warnings."""

from __future__ import annotations

from auditlog.models import LogEntry
from django.db import IntegrityError, transaction
from django.db.models import F

from core.archive import TournamentArchived, lock_tournament
from core.audit import created_changes, log_bulk
from soccer.models import Match, MatchReferee, Referee
from soccer.models.referee import has_covering_availability, team_conflict_message


def assignment_warnings(match, referee) -> list[str]:
    """Non-blocking soft issues for a manual assignment (may be empty)."""
    warnings: list[str] = []
    if match.scheduled_start is None:
        warnings.append("Match is not scheduled yet — availability can't be checked.")
    elif not has_covering_availability(referee, match):
        warnings.append("No availability window covering this match slot.")
    if not referee.league_eligibilities.filter(league_id=match.stage.league_id).exists():
        warnings.append(f"Referee is not marked eligible for {match.stage.league.name}.")
    if conflict := team_conflict_message(referee, match):
        warnings.append(conflict)
    return warnings


class AssignmentError(Exception):
    pass


def _lock_tournament(match):
    """Lock the match's tournament; an archive that landed after the view's check refuses."""
    try:
        lock_tournament(match.stage.league.tournament_id)
    except TournamentArchived as exc:
        raise AssignmentError(str(exc)) from exc


def assign_referee(
    match, referee, role: str = MatchReferee.Role.MAIN, *, actor=None
) -> MatchReferee:
    """Assign with only the hard guards; ``bulk_create`` bypasses the soft ``clean()`` checks."""
    if role not in MatchReferee.Role.values:
        raise AssignmentError(f"Unknown referee role {role!r}.")
    if not referee.active:
        raise AssignmentError("Referee is not active and cannot be assigned.")
    if referee.tournament_id != match.stage.league.tournament_id:
        raise AssignmentError("Referee belongs to a different tournament.")
    if match.is_bye:
        raise AssignmentError("Cannot assign a referee to a bye match.")
    try:
        with transaction.atomic():
            _lock_tournament(match)
            current = Match.objects.select_for_update().get(pk=match.pk)
            if current.status != Match.Status.SCHEDULED:
                raise AssignmentError("Only scheduled matches can have their referees changed.")
            rows = MatchReferee.objects.bulk_create(
                [MatchReferee(match=match, referee=referee, role=role)]
            )
            log_bulk(rows, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
            Match.objects.filter(pk=match.pk).update(version=F("version") + 1)
    except IntegrityError as exc:
        raise AssignmentError(f"{referee} is already assigned to {match.code}.") from exc
    return rows[0]


def assignable_referees(match):
    """Active referees in the match's tournament not already assigned, in seniority order."""
    assigned_ids = MatchReferee.objects.filter(match=match).values_list("referee_id", flat=True)
    return Referee.objects.filter(
        tournament_id=match.stage.league.tournament_id, active=True
    ).exclude(pk__in=assigned_ids)


def remove_referee(match, mr_pk) -> bool:
    """Delete the assignment row scoped to ``match``; True if one was removed."""
    with transaction.atomic():
        _lock_tournament(match)
        current = Match.objects.select_for_update().get(pk=match.pk)
        if current.status != Match.Status.SCHEDULED:
            raise AssignmentError("Only scheduled matches can have their referees changed.")
        deleted, _ = MatchReferee.objects.filter(match=match, pk=mr_pk).delete()
        if deleted:
            Match.objects.filter(pk=match.pk).update(version=F("version") + 1)
        return bool(deleted)
