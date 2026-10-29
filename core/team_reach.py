"""How staff reach a team: its contacts' Discord handles and phone numbers (#384).

Shown only to holders of ``Cap.TEAMS_REACH_VIEW`` (hosts, committees, admins and
scorekeepers). Storing them needs the contact's consent, so a row here always has it.
"""

from core.models import TeamContact


def attach_reach(teams) -> None:
    """Set ``team.reach_contacts`` on each of ``teams`` with one query (a team can repeat)."""
    by_id = {}
    for team in teams:
        by_id.setdefault(team.pk, []).append(team)
    found = {team_id: [] for team_id in by_id}
    for contact in reach_queryset().filter(team_id__in=by_id):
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
