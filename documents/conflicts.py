"""Reviewer conflicts of interest for the team materials (#402).

A reviewer is conflicted with a team when they are one of its contacts, have a recorded
conflict with it, or share an organization or a region with it. Each rule is configurable
per tournament (``Tournament.materials_conflicts_off``); all are on by default. A
"same qualifier tournament" rule may be added later.
"""

from core.affiliation import normalize_organizations, regions_overlap
from core.team_contacts import linked_teams

RULES = {
    "contacts": "The reviewer is a contact of the team",
    "recorded": "A conflict of interest is recorded for the reviewer and the team",
    "organization": "The reviewer and the team share an organization (school)",
    "region": "The reviewer and the team share a region",
}


def active_rules(tournament) -> list[str]:
    off = set(tournament.materials_conflicts_off or ())
    return [rule for rule in RULES if rule not in off]


def _folded(organizations) -> set[str]:
    return {name.casefold() for name in normalize_organizations(organizations or [])}


def conflict_reasons(user, league, teams=None) -> dict[int, list[str]]:
    """``{team_id: [reason, ...]}`` for the teams of ``league`` ``user`` may not review.

    A fixed number of queries, whatever the number of teams. ``teams`` narrows the check."""
    from soccer.models import Referee, RefereeTeamConflict

    if not getattr(user, "is_authenticated", False):
        return {}
    rules = set(active_rules(league.tournament))
    teams = list(teams if teams is not None else league.teams.all())
    reasons: dict[int, list[str]] = {}

    def flag(team_id, text):
        reasons.setdefault(team_id, []).append(text)

    ids = {team.pk for team in teams}
    if "contacts" in rules:
        for team_id in linked_teams(user).filter(pk__in=ids).values_list("pk", flat=True):
            flag(team_id, RULES["contacts"])
    referees = []
    if rules & {"recorded", "organization", "region"}:
        referees = list(Referee.objects.filter(tournament=league.tournament, user=user))
    if "recorded" in rules and referees:
        for team_id in RefereeTeamConflict.objects.filter(
            referee__in=referees, team_id__in=ids
        ).values_list("team_id", flat=True):
            flag(team_id, RULES["recorded"])
    if referees and rules & {"organization", "region"}:
        organizations = set().union(*(_folded(r.organizations) for r in referees))
        regions = [code for r in referees for code in (r.regions or [])]
        for team in teams:
            if "organization" in rules and organizations & _folded(team.organizations):
                flag(team.pk, RULES["organization"])
            if "region" in rules and regions_overlap(regions, team.regions):
                flag(team.pk, RULES["region"])
    return reasons
