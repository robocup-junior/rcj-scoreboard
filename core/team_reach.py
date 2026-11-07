"""How staff reach a team: its contacts' Discord handles and phone numbers (#384).

Shown only to holders of ``Cap.TEAMS_REACH_VIEW`` (hosts, committees, admins and
scorekeepers). Storing them needs the contact's consent, so a row here always has it.
"""

from django.db.models import F

from core.models import ContactKind, TeamContact


def attach_reach(teams) -> None:
    """Set ``team.reach_contacts`` on each of ``teams`` with one query (a team can repeat)."""
    by_id = {}
    for team in teams:
        by_id.setdefault(team.pk, []).append(team)
    found = {team_id: [] for team_id in by_id}
    contacts = list(
        reach_queryset()
        .filter(team_id__in=by_id)
        .annotate(tournament_id=F("team__league__tournament_id"))
    )
    # The kinds' names, one query for every tournament involved: no query per contact later.
    names: dict[int, dict[str, str]] = {}
    for tournament_id, key, name in ContactKind.objects.filter(
        tournament_id__in={c.tournament_id for c in contacts}
    ).values_list("tournament_id", "key", "name"):
        names.setdefault(tournament_id, {})[key] = name
    for contact in contacts:
        contact._kind_names = names.get(contact.tournament_id, {})
        found[contact.team_id].append(contact)
    for team_id, same in by_id.items():
        for team in same:
            team.reach_contacts = found[team_id]


def reach_queryset():
    return TeamContact.objects.exclude(discord_handle="", phone="").order_by("kind", "name", "pk")


def reach_contacts(team) -> list[TeamContact]:
    """The team's contacts with a handle or phone; reuses ``attach_reach``'s result."""
    if not hasattr(team, "reach_contacts"):
        attach_reach([team])
    return team.reach_contacts
