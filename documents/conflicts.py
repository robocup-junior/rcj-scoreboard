"""Reviewer conflicts of interest for team documents.

A reviewer is conflicted with a team when they are one of its contacts, have a recorded conflict
with it, or share an organization or a region with it. Each rule can be switched off per
tournament (``DocumentSettings.conflicts_off``); all are on by default.
"""

from django.db.models import Q

from core.affiliation import organization_keys, regions_overlap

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


def conflict_reasons(user, league, teams=None) -> dict[int, list[str]]:
    """``{team_id: [reason, ...]}`` for the teams of ``league`` ``user`` may not review.

    A fixed number of queries, whatever the number of teams. ``teams`` narrows the check."""
    if not getattr(user, "is_authenticated", False):
        return {}
    teams = teams if teams is not None else league.teams.all()
    return conflict_reasons_many([user], league.tournament, teams).get(user.pk, {})


def conflict_reasons_many(users, tournament, teams) -> dict[int, dict[int, list[str]]]:
    """``{user id: {team_id: [reason, ...]}}`` for the ``teams`` of ``tournament`` each of
    ``users`` may not review; a user without a conflict has no entry.

    A fixed number of queries (four at most), whatever the number of users and teams. A signed
    out user has no conflicts; an account that is switched off is no team's contact."""
    from core.models import TeamContact
    from soccer.models import Referee, RefereeTeamConflict

    users = [user for user in users if getattr(user, "is_authenticated", False)]
    teams = list(teams)
    if not users or not teams:
        return {}
    rules = set(active_rules(tournament))
    found: dict[tuple[int, int], dict[str, None]] = {}

    def flag(user_id, team_id, rule):
        found.setdefault((user_id, team_id), {})[rule] = None

    ids = {team.pk for team in teams}
    if "contacts" in rules:
        # ``core.teams.contacts.linked_teams``, for many accounts at once.
        by_email: dict[str, list[int]] = {}
        match = Q()
        for user in users:
            if user.is_active:
                by_email.setdefault(user.email.upper(), []).append(user.pk)
                match |= Q(email__iexact=user.email)
        if by_email:
            for team_id, email in TeamContact.objects.filter(match, team_id__in=ids).values_list(
                "team_id", "email"
            ):
                for user_id in by_email.get(email.upper(), ()):
                    flag(user_id, team_id, "contacts")
    referees: dict[int, list] = {}
    if rules & {"recorded", "organization", "region"}:
        for referee in Referee.objects.filter(
            tournament=tournament, person__user__in=users
        ).select_related("person"):
            referees.setdefault(referee.person.user_id, []).append(referee)
    if "recorded" in rules and referees:
        user_of = {r.pk: user_id for user_id, rows in referees.items() for r in rows}
        for referee_id, team_id in RefereeTeamConflict.objects.filter(
            referee__in=user_of, team_id__in=ids
        ).values_list("referee_id", "team_id"):
            flag(user_of[referee_id], team_id, "recorded")
    if referees and rules & {"organization", "region"}:
        team_keys = [(team, organization_keys(team.organizations)) for team in teams]
        for user_id, rows in referees.items():
            organizations = frozenset().union(*(organization_keys(r.organizations) for r in rows))
            regions = [code for r in rows for code in (r.regions or [])]
            for team, keys in team_keys:
                if "organization" in rules and organizations & keys:
                    flag(user_id, team.pk, "organization")
                if "region" in rules and regions_overlap(regions, team.regions):
                    flag(user_id, team.pk, "region")
    reasons: dict[int, dict[int, list[str]]] = {}
    for (user_id, team_id), flagged in found.items():
        # In the order of ``RULES``, each reason once.
        reasons.setdefault(user_id, {})[team_id] = [RULES[r] for r in RULES if r in flagged]
    return reasons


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
