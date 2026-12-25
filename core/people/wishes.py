"""What a volunteer's wishes name (``Person.preferred_roles``): the tournament's roles they stand
for, how the pages show them, and the applications grouped by them.

A wish names its role by name, in a league or in none. A Referee wish (``REFEREE_WISH``) is the
offer to referee: it names the referee role, whatever that role is called."""

from dataclasses import dataclass

from core.people.models import REFEREE_WISH, Person, Role
from core.people.role_tokens import GENERAL_GROUP_LABEL
from core.people.service import REFEREE_ROLE
from core.roles import Sport


def shown_wishes(person) -> list[dict]:
    """``person``'s wishes, best first, each with the ``label`` the pages show: the referee wish
    reads as the role does everywhere else ("Soccer: Referee"), not as the wish's own name."""
    return [
        {**wish, "label": REFEREE_ROLE if wish["role_name"] == REFEREE_WISH else wish["role_name"]}
        for wish in person.wishes
    ]


def _wish_role(wish, roles) -> Role | None:
    """The role of ``roles`` that one wish names: by name (a Referee wish: the referee role) in
    the wished league, else the one of no league."""
    name, league = wish["role_name"], (wish["league"] or "").strip().casefold()
    if name == REFEREE_WISH:
        named = [role for role in roles if role.is_referee]
    else:
        named = [role for role in roles if role.name.casefold() == name.strip().casefold()]
    in_league = [role for role in named if role.league_id and role.league.name.casefold() == league]
    general = [role for role in named if not role.league_id]
    return next(iter(in_league or general), None)


def wished_roles(person, roles, *, first_only=False) -> list[Role]:
    """The roles of ``roles`` that ``person``'s wishes name, best first; a league pick without
    an offer to referee (a Volunteer wish) names none. ``first_only``: only their first wish."""
    wishes = person.wishes[:1] if first_only else person.wishes
    found = (_wish_role(wish, roles) for wish in wishes)
    return list(dict.fromkeys(role for role in found if role is not None))


def role_wish(role) -> dict:
    """A wish for ``role`` as ``Person.preferred_roles`` stores it, rank aside: a referee role is
    a Referee wish, which is the offer to referee."""
    return {
        "role_name": REFEREE_WISH if role.is_referee else role.name,
        "league": role.league.name if role.league_id else None,
    }


def rename_role_wishes(role, old_name: str, old_league: str | None, *, to=None) -> None:
    """Point the tournament's wishes for ``role`` under its ``old_name`` (in ``old_league``, the
    name of the league it had, or None) at its new name, or at the role ``to`` that replaces it:
    a wish names its role by name (:func:`role_wish`), so a rename or replacement would otherwise
    orphan it. A league role takes the wishes in its league; a general role those of no league,
    or of a league without a role of that name (:func:`_wish_role`). A Referee wish names no
    role name."""
    old = old_name.strip().casefold()
    new_name = role_wish(to or role)["role_name"]
    if role.is_referee or old == new_name.strip().casefold():
        return
    own_league = old_league.strip().casefold() if old_league else None
    league_roles = Role.objects.filter(
        tournament=role.tournament_id, league__isnull=False, name__iexact=old_name.strip()
    ).values_list("league__name", flat=True)
    still_named = {name.strip().casefold() for name in league_roles}

    def renamed(wishes):
        out = []
        for wish in wishes or []:
            league = (wish["league"] or "").strip().casefold() or None
            ours = league == own_league if own_league else league not in still_named
            if wish["role_name"].strip().casefold() == old and ours:
                wish = {**wish, "role_name": new_name}
            out.append(wish)
        return out

    for person in Person.objects.filter(tournament=role.tournament_id).exclude(preferred_roles=[]):
        wishes = renamed(person.preferred_roles)
        if wishes != person.preferred_roles:
            person.preferred_roles = wishes
            # The copy a decider last saw is renamed too, so a rename marks nobody as updated.
            seen = person.application_decided or {}
            if "wishes" in seen:
                person.application_decided = {**seen, "wishes": renamed(seen["wishes"])}
            person.save(update_fields=["preferred_roles", "application_decided"])


def first_wish_sport(person) -> str:
    """The sport of ``person``'s best ranked wish: its league's, else its role's (the Referee
    wish: Soccer). "" for a role of no sport, and when they have no wish."""
    if not (wishes := person.wishes):
        return ""
    wish = wishes[0]
    if wish["league"]:
        league = person.wished_league(wish)
        return league.league_type if league is not None else ""
    return person.role_wish_sport(wish)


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
    for sport in [*(s.value for s in Sport.ordered()), ""]:
        if sport not in by_sport:
            continue
        label = Sport(sport).label if sport else GENERAL_GROUP_LABEL
        folded = bool(picked) and sport not in picked
        groups.append(WishGroup(sport, label, by_sport[sport], folded))
    return groups
