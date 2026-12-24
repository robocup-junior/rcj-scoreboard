"""Reviewer conflicts of interest for team documents.

A reviewer is conflicted with a team when they are one of its contacts, have a recorded conflict
with it, or share an organization or a region with it. Each rule can be switched off per
tournament (``DocumentSettings.conflicts_off``); all are on by default.
"""

from core.affiliation import organization_keys, regions_overlap
from core.teams.contacts import linked_team_ids

RULES = {
    "contacts": "The reviewer is a contact of the team",
    "recorded": "A conflict of interest is recorded for the reviewer and the team",
    "organization": "The reviewer and the team share an organization (school)",
    "region": "The reviewer and the team share a region",
}


def switched_off(tournament) -> set[str]:
    """The rule keys switched off in ``tournament`` (none when it has no settings row)."""
    from documents.models import DocumentSettings

    row = DocumentSettings.objects.filter(tournament=tournament).first()
    return set(row.conflicts_off or ()) if row else set()


def active_rules(tournament) -> list[str]:
    off = switched_off(tournament)
    return [rule for rule in RULES if rule not in off]


def save_rules(tournament, on) -> None:
    """Keep the rules in ``on`` switched on and every other rule off."""
    from documents.models import DocumentSettings

    off = [rule for rule in RULES if rule not in set(on)]
    row, _ = DocumentSettings.objects.get_or_create(tournament=tournament)
    if row.conflicts_off != off:
        row.conflicts_off = off
        row.save(update_fields=["conflicts_off"])


def conflicts_of_users(users, tournament, teams) -> dict[int, dict[int, list[str]]]:
    """``{user pk: {team pk: [reason, ...]}}``: the ``teams`` of ``tournament`` each of ``users``
    may not review (every user has an entry). At most four queries, whatever the number of users,
    teams and leagues: use it instead of ``conflict_reasons`` in a loop."""
    from soccer.models import Referee, RefereeTeamConflict

    users = list(users)
    found: dict[int, dict[int, list[str]]] = {user.pk: {} for user in users}
    teams = list(teams)
    if not users or not teams:
        return found
    rules = set(active_rules(tournament))

    def flag(user_id, team_id, rule):
        found[user_id].setdefault(team_id, []).append(RULES[rule])

    ids = {team.pk for team in teams}
    if "contacts" in rules:
        for user_id, team_ids in linked_team_ids(users, ids).items():
            for team_id in team_ids:
                flag(user_id, team_id, "contacts")
    referees = {}  # referee pk -> Referee
    if rules & {"recorded", "organization", "region"}:
        referees = {
            r.pk: r
            for r in Referee.objects.filter(
                tournament=tournament, person__user__in=users
            ).select_related("person")
        }
    if "recorded" in rules and referees:
        for referee_id, team_id in RefereeTeamConflict.objects.filter(
            referee__in=referees, team_id__in=ids
        ).values_list("referee_id", "team_id"):
            flag(referees[referee_id].person.user_id, team_id, "recorded")
    if referees and rules & {"organization", "region"}:
        keys = {team.pk: organization_keys(team.organizations) for team in teams}
        for referee in referees.values():
            organizations = organization_keys(referee.organizations)
            for team in teams:
                if "organization" in rules and organizations & keys[team.pk]:
                    flag(referee.person.user_id, team.pk, "organization")
                if "region" in rules and regions_overlap(referee.regions or [], team.regions):
                    flag(referee.person.user_id, team.pk, "region")
    return found


def conflict_reasons(user, league, teams=None) -> dict[int, list[str]]:
    """``{team_id: [reason, ...]}`` for the teams of ``league`` ``user`` may not review.

    A fixed number of queries, whatever the number of teams. ``teams`` narrows the check."""
    if not getattr(user, "is_authenticated", False):
        return {}
    teams = teams if teams is not None else league.teams.all()
    return conflicts_of_users([user], league.tournament, teams)[user.pk]


def is_conflicted(user, document, team) -> list[str]:
    """Why ``user`` may not review ``team``'s hand-in of ``document`` (empty: they may). A
    host's explicit, confirmed assignment of the reviewer to this team lifts the conflict (the
    confirmation is in the activity log)."""
    from documents.models import ReviewAssignment

    reasons = conflict_reasons(user, document.league, [team]).get(team.pk, [])
    if (
        reasons
        and ReviewAssignment.objects.filter(
            review_block__document=document,
            reviewer__user=user,
            team=team,
            conflict_confirmed=True,
        ).exists()
    ):
        return []
    return reasons
