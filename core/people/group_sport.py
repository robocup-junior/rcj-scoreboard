"""A volunteer's group and its sport. Apart from ``core.people.groups``, which reads the
approvers: ``core.people.approval`` and ``core.people.approvers`` must not import it."""

from core.people.approval_models import ApplicationDecision, ApprovalMode
from core.people.models import Person
from core.roles import SPORTS_ORDERED, Sport

#: The value a picker posts for General Volunteers; a league posts its id, and a whole sport
#: (:func:`sport_value`) this prefix and its name.
GENERAL = "general"
_SPORT = "sport-"

#: The fields a group is kept in (:func:`core.people.groups.set_group`).
GROUP_FIELDS = ("group_league", "group_sport", "general_volunteer")


def leave_group(person) -> None:
    """Take ``person`` out of their group. Saves nothing."""
    person.group_league, person.group_sport, person.general_volunteer = None, "", False


def sport_value(sport: str) -> str:
    """The picker value of the whole of ``sport``, whose committee picks the league later."""
    return f"{_SPORT}{sport}"


def sport_in(value: str) -> str:
    """The sport a :func:`sport_value` names, ``""`` for any other group."""
    sport = value.removeprefix(_SPORT)
    return sport if sport != value and sport in Sport else ""


def sport_of_group(person) -> str:
    """The sport of ``person``'s league, or the whole sport they are in; else ``""``."""
    return person.group_league.league_type if person.group_league_id else person.group_sport


def split_sports(leagues) -> list[Sport]:
    """The sports with several ``leagues``: those somebody can be sent to as a whole."""
    of_sport = [league.league_type for league in leagues]
    return [sport for sport in SPORTS_ORDERED if of_sport.count(sport) > 1]


def international(person) -> bool:
    return person.tournament.approval_mode == ApprovalMode.INTERNATIONAL


def committees_accept(tournament) -> bool:
    """Whether applications go to a league committee: always at an international tournament, at a
    standard one when its organizers want that."""
    return tournament.approval_mode == ApprovalMode.INTERNATIONAL or tournament.committees_accept


def left_by_loc(person) -> bool:
    """Whether the LOC handed ``person``'s application to the execs, and nobody passed it on."""
    if not person.handed_back_at:
        return False
    backs = [
        step
        for step in person.application_decisions.all()
        if step.action == ApplicationDecision.Action.HAND_BACK
    ]
    return bool(backs) and max(backs, key=lambda step: step.pk).side == "loc"


def shown_sport(person) -> str | None:
    """A committee sees an application only once an organizer (or the LOC, for its own region)
    sent it one: the sport it was sent to, ``""`` when no committee may see it. None for someone
    accepted, whom the rule does not cover."""
    if person.status == Person.Status.APPROVED:
        return None
    return sport_of_group(person) if person.status == Person.Status.APPLIED else ""


def join_group_sport(person) -> None:
    """Make the sport of ``person``'s group their first one, so its committee finds them."""
    if sport := sport_of_group(person):
        person.set_disciplines([sport, *person.discipline_list])
        person.save(update_fields=["league_type", "disciplines"])


def wished_groups(person, leagues) -> list[str]:
    """The groups ``person``'s role wishes name, best first. A wish for a sport's role that names
    no league is for the sport's one league here, or for the whole sport when it has several."""
    found = []
    for wish in sorted(person.preferred_roles or [], key=lambda wish: wish["rank"]):
        if wish["league"]:
            league = person.leagues_by_name.get(wish["league"].strip().casefold())
            if league is not None:
                found.append(str(league.pk))
        elif sport := person.role_wish_sport(wish):
            of_sport = [league for league in leagues if league.league_type == sport]
            if of_sport:
                one = len(of_sport) == 1
                found.append(str(of_sport[0].pk) if one else sport_value(sport))
        else:
            found.append(GENERAL)
    return list(dict.fromkeys(found))


def routed_sport(person) -> str:
    """The sport whose league committee ``person``'s application is with, which is only where an
    organizer or the LOC sent it (:func:`shown_sport`), until it is chosen; empty when it is with
    the organizers. Someone accepted stays with the committee of their league."""
    if person.status == Person.Status.APPROVED:
        return sport_of_group(person)
    return "" if person.chosen_at else shown_sport(person) or ""


def committee_sports_of(person) -> set[str]:
    """The sports whose league committees ``person`` is with: that of :func:`routed_sport`.
    Someone accepted who has no group yet stays with those of their wishes and disciplines."""
    if person.status == Person.Status.APPROVED and not (
        sport_of_group(person) or person.general_volunteer
    ):
        return person.wished_sports() | set(person.discipline_list)
    return {routed_sport(person)} - {""}
