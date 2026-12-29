"""Reviewer conflicts of interest for team documents.

A reviewer is conflicted with a team when they are one of its contacts, have a recorded conflict
with it, or share an organization or a region with it. Each rule can be switched off per
tournament (``DocumentSettings.conflicts_off``); all are on by default.
"""

from django.utils.translation import gettext_lazy as _

from core.affiliation import organization_keys, regions_overlap
from core.teams.contacts import linked_teams

RULES = {
    "contacts": _("The reviewer is a contact of the team"),
    "recorded": _("A conflict of interest is recorded for the reviewer and the team"),
    "organization": _("The reviewer and the team share an organization (school)"),
    "region": _("The reviewer and the team share a region"),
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
    row, _created = DocumentSettings.objects.get_or_create(tournament=tournament)
    if row.conflicts_off != off:
        row.conflicts_off = off
        row.save(update_fields=["conflicts_off"])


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
        reasons.setdefault(team_id, []).append(str(text))

    ids = {team.pk for team in teams}
    if "contacts" in rules:
        for team_id in linked_teams(user).filter(pk__in=ids).values_list("pk", flat=True):
            flag(team_id, RULES["contacts"])
    referees = []
    if rules & {"recorded", "organization", "region"}:
        referees = list(Referee.objects.filter(tournament=league.tournament, person__user=user))
    if "recorded" in rules and referees:
        for team_id in RefereeTeamConflict.objects.filter(
            referee__in=referees, team_id__in=ids
        ).values_list("team_id", flat=True):
            flag(team_id, RULES["recorded"])
    if referees and rules & {"organization", "region"}:
        organizations = frozenset().union(*(organization_keys(r.organizations) for r in referees))
        regions = [code for r in referees for code in (r.regions or [])]
        for team in teams:
            if "organization" in rules and organizations & organization_keys(team.organizations):
                flag(team.pk, RULES["organization"])
            if "region" in rules and regions_overlap(regions, team.regions):
                flag(team.pk, RULES["region"])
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
