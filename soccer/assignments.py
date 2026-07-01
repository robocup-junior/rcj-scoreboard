"""Host-initiated manual referee assignment (relaxed).

The bulk auto-placer and the admin inline create ``MatchReferee`` rows
through ``MatchReferee.clean()`` (strict: availability window + league
eligibility + no team conflict required). This service is the *host
override* path: it enforces only the hard structural guards and reports
the rest as non-blocking warnings, so a host can place a specific
referee even before availability windows are entered.

It persists via ``MatchReferee.objects.bulk_create`` — the model's
documented raw-write escape hatch that bypasses ``clean()`` and the
``m2m_changed`` guard. The read-only predicate helpers below mirror the
ORM filters in ``MatchReferee.clean`` / ``scheduling.check_referee_eligibility``;
we mirror rather than refactor that validated code on purpose.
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
        referee=referee,
        starts_at__lte=match.scheduled_start,
        ends_at__gte=end,
    ).exists()


def _league_eligible(referee, match) -> bool:
    return RefereeLeagueEligibility.objects.filter(
        referee=referee, league_id=match.stage.league_id
    ).exists()


def _conflicted_sides(referee, match) -> list[str]:
    team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
    if not team_ids:
        return []
    conflicted = set(
        RefereeTeamConflict.objects.filter(referee=referee, team_id__in=team_ids).values_list(
            "team_id", flat=True
        )
    )
    sides = []
    if match.home_team_id in conflicted:
        sides.append("home")
    if match.away_team_id in conflicted:
        sides.append("away")
    return sides


def assignment_warnings(match, referee) -> list[str]:
    """Non-blocking soft issues for a manual assignment (may be empty)."""
    warnings: list[str] = []
    if match.scheduled_start is None:
        warnings.append("Match is not scheduled yet — availability can't be checked.")
    elif not _has_covering_window(referee, match):
        warnings.append("No availability window covering this match slot.")
    if not _league_eligible(referee, match):
        warnings.append(f"Referee is not marked eligible for {match.stage.league.name}.")
    sides = _conflicted_sides(referee, match)
    if sides:
        suffix = "s" if len(sides) > 1 else ""
        warnings.append(f"Referee has a conflict with the {' and '.join(sides)} team{suffix}.")
    return warnings


class AssignmentError(Exception):
    """A manual assignment violated a hard structural guard."""


def assign_referee(match, referee, role: str = MatchReferee.Role.MAIN) -> MatchReferee:
    """Assign ``referee`` to ``match`` with ``role``, relaxed.

    Enforces only the hard guards (active, same tournament, not a bye,
    known role, not already assigned) and persists via bulk_create,
    bypassing the soft ``clean()`` checks. Raises ``AssignmentError``
    with a user-facing message on any hard-guard failure.
    """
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
    # role is already validated against MatchReferee.Role.values above, so the
    # (match, referee) unique constraint is the only constraint that can
    # realistically fire here — the "already assigned" message is accurate.
    except IntegrityError as exc:
        raise AssignmentError(f"{referee} is already assigned to {match.code}.") from exc
    return rows[0]


def assignable_referees(match):
    """Active referees in the match's tournament not already assigned."""
    tournament_id = match.stage.league.tournament_id
    assigned_ids = MatchReferee.objects.filter(match=match).values_list("referee_id", flat=True)
    return (
        Referee.objects.filter(tournament_id=tournament_id, active=True)
        .exclude(pk__in=assigned_ids)
        .order_by(F("position").asc(nulls_last=True), "last_name", "first_name")
    )


def remove_referee(match, mr_pk) -> bool:
    """Delete the assignment row scoped to ``match``. True if one was removed."""
    deleted, _ = MatchReferee.objects.filter(match=match, pk=mr_pk).delete()
    return bool(deleted)
