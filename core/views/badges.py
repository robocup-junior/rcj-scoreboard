"""Printed name badges, built from the same authorized rows as Teams and Everyone."""

from dataclasses import dataclass

from core.models import League, TeamContact
from core.teams import contact_kinds


@dataclass(frozen=True)
class Badge:
    name: str
    role: str
    group: str


def badge_context(badges, back_label):
    """Use row positions as keys so namesakes can be picked separately."""
    badges = list(badges)
    choices = [
        (i, " · ".join(filter(None, (badge.name or "Blank name", badge.group, badge.role))))
        for i, badge in enumerate(badges)
    ]
    return {
        "badges": badges,
        "badge_choices": choices,
        "badge_ids": range(len(badges)),
        "back_label": back_label,
    }


def team_badges(teams, tournament):
    """One badge per roster contact. Leave room to write a missing name by hand.

    Old imports can have a mentor but no contacts. Never put addresses or the
    free-text members field on the printout.
    """
    mentor = None
    for team in teams:
        group = f"{team.name} · {team.league.abbrev}"
        contacts = team.contacts.all()
        if not contacts:
            if mentor is None:
                mentor = contact_kinds.name_map(tournament).get(
                    "mentor", TeamContact.Kind.MENTOR.label
                )
            yield Badge(
                team.mentor_name.strip(),
                mentor if team.mentor_name else "Team",
                group,
            )
        for contact in contacts:
            yield Badge(contact.name.strip(), contact.get_kind_display(), group)


def people_badges(people, sport):
    """Use only the roles shown on this list, including on a sport committee's page."""
    for person in people:
        sports = [sport] if sport else person.discipline_list
        group = " · ".join(League.Type(key).label for key in sports)
        yield Badge(person.full_name.strip(), " · ".join(person.role_summary) or "Volunteer", group)
