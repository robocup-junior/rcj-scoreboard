"""Host-initiated manual referee assignment.

Unlike the auto-placer (which goes through the strict ``MatchReferee.clean()``), this
path enforces only the hard structural guards and reports availability / eligibility /
team-conflict problems as non-blocking warnings.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.db.models import F

from soccer.models import (
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.scheduling import effective_match_duration


def _has_covering_window(referee, match) -> bool:
    end = match.scheduled_start + effective_match_duration(match)
    return RefereeAvailability.objects.filter(
        referee=referee, starts_at__lte=match.scheduled_start, ends_at__gte=end
    ).exists()


def _conflicted_sides(referee, match) -> list[str]:
    team_ids = {"home": match.home_team_id, "away": match.away_team_id}
    conflicted = set(
        RefereeTeamConflict.objects.filter(
            referee=referee, team_id__in=[tid for tid in team_ids.values() if tid is not None]
        ).values_list("team_id", flat=True)
    )
    return [side for side, tid in team_ids.items() if tid in conflicted]


def assignment_warnings(match, referee) -> list[str]:
    """Non-blocking soft issues for a manual assignment (may be empty)."""
    warnings: list[str] = []
    if match.scheduled_start is None:
        warnings.append("Match is not scheduled yet — availability can't be checked.")
    elif not _has_covering_window(referee, match):
        warnings.append("No availability window covering this match slot.")
    if not RefereeLeagueEligibility.objects.filter(
        referee=referee, league_id=match.stage.league_id
    ).exists():
        warnings.append(f"Referee is not marked eligible for {match.stage.league.name}.")
    if sides := _conflicted_sides(referee, match):
        suffix = "s" if len(sides) > 1 else ""
        warnings.append(f"Referee has a conflict with the {' and '.join(sides)} team{suffix}.")
    return warnings


class AssignmentError(Exception):
    """A manual assignment violated a hard structural guard."""


def assign_referee(match, referee, role: str = MatchReferee.Role.MAIN) -> MatchReferee:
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
            rows = MatchReferee.objects.bulk_create(
                [MatchReferee(match=match, referee=referee, role=role)]
            )
    except IntegrityError as exc:
        raise AssignmentError(f"{referee} is already assigned to {match.code}.") from exc
    return rows[0]


def assignable_referees(match):
    """Active referees in the match's tournament not already assigned."""
    assigned_ids = MatchReferee.objects.filter(match=match).values_list("referee_id", flat=True)
    return (
        Referee.objects.filter(tournament_id=match.stage.league.tournament_id, active=True)
        .exclude(pk__in=assigned_ids)
        .order_by(F("position").asc(nulls_last=True), "last_name", "first_name")
    )


def remove_referee(match, mr_pk) -> bool:
    """Delete the assignment row scoped to ``match``; True if one was removed."""
    deleted, _ = MatchReferee.objects.filter(match=match, pk=mr_pk).delete()
    return bool(deleted)
