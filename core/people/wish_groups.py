"""Volunteer applications in groups: one per league type of the league the applicant chose
(of several, the first in the tournament's list), or (not asked) of their first wish.

A wish for a role of a league counts for that league's sport; a wish for a role of no league
counts for the role's sport (the Referee wish: Soccer). An application whose first wish is for a
role of no sport, or that has no wish, is in the group "General Volunteers".
"""

from dataclasses import dataclass

from core.people.groups import GENERAL
from core.people.role_tokens import GENERAL_GROUP_LABEL
from core.roles import SPORTS_ORDERED, Sport


def first_wish_sport(person) -> str:
    """The sport of the league ``person`` prefers, else (not asked) of their best ranked wish; ""
    when it has none."""
    if chosen := person.chosen_leagues:
        return chosen[0].league_type
    if person.preferred_groups:
        return ""
    wishes = person.preferred_roles or []
    if not wishes:
        return ""
    wish = min(wishes, key=lambda wish: wish["rank"])
    if wish["league"]:
        league = person.leagues_by_name.get(wish["league"].strip().casefold())
        return league.league_type if league is not None else ""
    return person.role_wish_sport(wish)


def preferred_leagues(person) -> list[str]:
    """What the lists show of where ``person`` would like to help: the leagues they chose and
    General Volunteers. Someone who was not asked: from their wishes, best first and each once, the
    league of each wish, Rescue, Soccer or OnStage when its role is of no one league, else General Volunteers.
    The roles themselves are on the full application."""
    names = [league.name for league in person.chosen_leagues]
    if GENERAL in person.preferred_groups:
        names.append(GENERAL_GROUP_LABEL)
    if names:
        return names
    for wish in sorted(person.preferred_roles or [], key=lambda wish: wish["rank"]):
        if wish["league"]:
            names.append(wish["league"])
        elif sport := person.role_wish_sport(wish):
            names.append(Sport(sport).label)
        else:
            names.append(GENERAL_GROUP_LABEL)
    return list(dict.fromkeys(names))


@dataclass
class WishGroup:
    sport: str
    label: str
    people: list
    #: Whether the group starts folded.
    folded: bool = False


def wish_groups(people, picked_sports=()) -> list[WishGroup]:
    """``people`` in groups by :func:`first_wish_sport`, the sports in the site's order and
    "General Volunteers" last, each group in the order of ``people``. Empty groups are left out.
    With ``picked_sports`` (the page's sport filter) only those groups start unfolded."""
    by_sport: dict[str, list] = {}
    for person in people:
        by_sport.setdefault(first_wish_sport(person), []).append(person)
    picked = set(picked_sports)
    groups = []
    for sport in [*(s.value for s in SPORTS_ORDERED), ""]:
        if sport not in by_sport:
            continue
        label = Sport(sport).label if sport else GENERAL_GROUP_LABEL
        folded = bool(picked) and sport not in picked
        groups.append(WishGroup(sport, label, by_sport[sport], folded))
    return groups
