"""Manual referee assignment: hard guards (structure and conflicts of interest); the other
``clean()`` rules (availability, league eligibility) become warnings."""

from __future__ import annotations

from auditlog.models import LogEntry
from django.db import IntegrityError, transaction
from django.db.models import F, Q

from core.audit import created_changes, log_bulk
from core.models import Tournament
from soccer.models import Match, MatchReferee, Referee, RefereeTeamConflict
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


def assign_referee(
    match, referee, role: str = MatchReferee.Role.MAIN, *, actor=None
) -> MatchReferee:
    """Assign with the hard guards; ``bulk_create`` bypasses the soft ``clean()`` checks.

    A conflict of interest is a hard guard, checked under the tournament lock that
    ``update_conflicts`` also takes, so the two cannot interleave.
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
            Tournament.objects.select_for_update().get(pk=match.stage.league.tournament_id)
            current = Match.objects.select_for_update().get(pk=match.pk)
            if current.status != Match.Status.SCHEDULED:
                raise AssignmentError("Only scheduled matches can have their referees changed.")
            if conflict := conflict_label(referee, current):
                raise AssignmentError(
                    f"{referee} cannot referee {match.code}: {conflict}. "
                    "Remove the conflict on their referee page first if it no longer applies."
                )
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


def _sides_label(sides: list[tuple[str, str]]) -> str:
    """``[("home", "Alpha")]`` -> ``"conflict of interest with the home team (Alpha)"``."""
    names = " and ".join(f"{side} team ({name})" for side, name in sides)
    return f"conflict of interest with the {names}"


def _match_sides(match) -> dict[int, str]:
    sides = {match.home_team_id: "home", match.away_team_id: "away"}
    sides.pop(None, None)
    return sides


def conflict_label(referee, match) -> str | None:
    """Why ``referee`` may not take ``match`` because of a team conflict, else ``None``.

    Names the teams but never the host-only ``reason``.
    """
    return conflict_labels(match, [referee.pk]).get(referee.pk)


def conflict_labels(match, referee_ids=None) -> dict[int, str]:
    """Referee id -> :func:`conflict_label` for every conflicted referee, in one query."""
    sides = _match_sides(match)
    if not sides:
        return {}
    rows = RefereeTeamConflict.objects.filter(team_id__in=sides).order_by("team__name")
    if referee_ids is not None:
        rows = rows.filter(referee_id__in=referee_ids)
    found: dict[int, list[tuple[str, str]]] = {}
    for referee_id, team_id, team_name in rows.values_list("referee_id", "team_id", "team__name"):
        found.setdefault(referee_id, []).append((sides[team_id], team_name))
    order = {"home": 0, "away": 1}
    return {
        referee_id: _sides_label(sorted(pairs, key=lambda pair: order[pair[0]]))
        for referee_id, pairs in found.items()
    }


def assign_choices(match) -> list[dict]:
    """The manual picker's options: each assignable referee, and why they are blocked (if so)."""
    referees = list(assignable_referees(match))
    blocked = conflict_labels(match, [ref.pk for ref in referees])
    return [{"referee": ref, "blocked": blocked.get(ref.pk)} for ref in referees]


def scheduled_assignments_against(referee, team_ids) -> list[Match]:
    """Matches still to play where ``referee`` is assigned and a team in ``team_ids`` plays.

    Adding a conflict with such a team would leave a forbidden assignment behind.
    """
    if referee.pk is None or not team_ids:
        return []
    return list(
        Match.objects.filter(
            match_referees__referee=referee, status=Match.Status.SCHEDULED, is_bye=False
        )
        .filter(Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids))
        .order_by("scheduled_start", "code")
        .distinct()
    )


def remove_referee(match, mr_pk) -> bool:
    """Delete the assignment row scoped to ``match``; True if one was removed."""
    with transaction.atomic():
        Tournament.objects.select_for_update().get(pk=match.stage.league.tournament_id)
        current = Match.objects.select_for_update().get(pk=match.pk)
        if current.status != Match.Status.SCHEDULED:
            raise AssignmentError("Only scheduled matches can have their referees changed.")
        deleted, _ = MatchReferee.objects.filter(match=match, pk=mr_pk).delete()
        if deleted:
            Match.objects.filter(pk=match.pk).update(version=F("version") + 1)
        return bool(deleted)


def conflict_blocker_message(referee, team_ids) -> str | None:
    """Why conflicts with ``team_ids`` can't be added yet (upcoming assignments), else ``None``."""
    matches = scheduled_assignments_against(referee, set(team_ids))
    if not matches:
        return None
    codes = ", ".join(match.code for match in matches)
    return (
        f"{referee.first_name} {referee.last_name} is still assigned to {codes} with a "
        "selected team. Reassign those matches first."
    )


def update_conflicts(referee, *, add=(), remove=(), reason: str = "") -> None:
    """Add / remove team conflicts one row at a time, so auditlog logs each change.

    Runs under the tournament lock ``assign_referee`` takes, and re-checks that no upcoming
    assignment would be left in conflict. ``reason`` only applies to the added rows.
    """
    add, remove = set(add), set(remove)
    with transaction.atomic():
        Tournament.objects.select_for_update().get(pk=referee.tournament_id)
        if message := conflict_blocker_message(referee, add):
            raise AssignmentError(message)
        for team_id in sorted(add):
            RefereeTeamConflict.objects.get_or_create(
                referee=referee, team_id=team_id, defaults={"reason": reason}
            )
        for row in referee.conflicts.filter(team_id__in=remove):
            row.delete()
