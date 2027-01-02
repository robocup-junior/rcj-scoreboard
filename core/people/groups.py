"""The group an accepted volunteer belongs to: one league, or General Volunteers. Badges,
assignments and registration go by it.

The approval picks the group and no role. The roles come afterwards, on the Groups page
(``core.views.volunteer_groups``), from whoever runs the group: the league committees (their
own leagues and General Volunteers), the organizers and the LOC (every group). Only the
organizers pick the league committees.

A person's group is ``Person.group_league`` or ``Person.general_volunteer``. Before they are
accepted a league there is where an organizer sent the application
(``core.people.group_sport.routed_sport``).
"""

from django.utils.translation import gettext

from core.people.approvers import loc_regions
from core.people.default_roles import in_role_order
from core.people.group_sport import (
    GENERAL,
    GROUP_FIELDS,
    split_sports,
    sport_in,
    sport_value,
    wished_groups,
)
from core.people.models import Person, Role
from core.people.service import assignable_roles
from core.roles import REVIEWER_ROLE_KEYS, SPORTS_ORDERED, Cap, Sport

#: The Groups page's tab of the accepted people who have no group yet.
NONE = "none"
NO_GROUP_LABEL = "No group yet"


def general_volunteers() -> str:
    """The name of the group in the reader's language."""
    return gettext("General Volunteers")


def group_value(person) -> str:
    """The picker value of ``person``'s group, ``""`` for none."""
    if person.group_league_id:
        return str(person.group_league_id)
    if person.group_sport:
        return sport_value(person.group_sport)
    return GENERAL if person.general_volunteer else ""


def group_label(person) -> str:
    if person.group_league_id:
        return person.group_league.name
    if person.group_sport:
        return Sport(person.group_sport).label
    return general_volunteers() if person.general_volunteer else ""


def league_choices(leagues) -> list[tuple[str, str]]:
    """``(value, label)`` of what a league committee gets: each of ``leagues`` in their order,
    then the whole of each sport that has several of them."""
    return [
        *((str(league.pk), league.name) for league in leagues),
        *((sport_value(sport), f"{sport.label}, any league") for sport in split_sports(leagues)),
    ]


def group_choices(leagues) -> list[tuple[str, str]]:
    """``(value, label)`` of every group: :func:`league_choices`, then General Volunteers."""
    return [*league_choices(leagues), (GENERAL, general_volunteers())]


def chosen_groups(person, leagues) -> list[str]:
    """The picker values of where ``person`` would like to help: the groups their wishes name."""
    chosen = wished_groups(person, leagues)
    return [value for value, _ in group_choices(leagues) if value in chosen]


def suggested_group(person, leagues) -> str:
    """The group an approval starts with: the one ``person`` is in, else that of their best wish
    that names one, else ``""``: the approver picks."""
    if value := group_value(person):
        return value
    return next(iter(wished_groups(person, leagues)), "")


def first_league(person, leagues) -> str:
    """The league (or whole sport) an exec sends ``person``'s application to first: the suggested
    one, else the first one they chose, as the lists show them; ``""`` for someone who chose
    none."""
    names = {value for value, _label in league_choices(leagues)}
    chosen = [suggested_group(person, leagues), *chosen_groups(person, leagues)]
    return next((value for value in chosen if value in names), "")


def set_group(person, value: str, leagues) -> bool:
    """Put ``person`` in the group ``value`` names; False, and nothing saved, when it is none of
    ``leagues``, nor the whole of one of their sports, nor General Volunteers."""
    if value not in dict(group_choices(leagues)):
        return False
    person.group_league = next((league for league in leagues if str(league.pk) == value), None)
    person.group_sport, person.general_volunteer = sport_in(value), value == GENERAL
    person.save(update_fields=GROUP_FIELDS)
    return True


def only_league(person):
    """The one league the roles ``person`` holds are for, None when they name none or several (a
    role of a sport is for all its leagues)."""
    roles = [assignment.role for assignment in person.assignments.select_related("role__league")]
    sports = {role.decided_by_sport for role in roles if not role.league_id}
    own = {role.league_id for role in roles}
    leagues = person.tournament.leagues.all()
    found = [league for league in leagues if league.pk in own or league.league_type in sports]
    return found[0] if len(found) == 1 else None


def in_group(people, value: str):
    """Those of ``people`` (a queryset) in the group ``value`` names."""
    if value == NONE:
        return people.filter(group_league=None, group_sport="", general_volunteer=False)
    if value == GENERAL:
        return people.filter(general_volunteer=True)
    if sport := sport_in(value):
        return people.filter(group_sport=sport)
    return people.filter(group_league=value)


class GroupRights:
    """What ``user`` does on the Groups page. Organizers and the LOC of a region see and
    fill every group (``places``); a league committee sees its leagues and General Volunteers, and
    moves people between the leagues of its own sport (:meth:`targets`).
    Nobody but an organizer changes their own row (:meth:`own_row`)."""

    def __init__(self, user, tournament, staff):
        self.user, self.tournament, self.staff = user, tournament, staff
        self.organizer = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps()
        #: A LOC group without a region gives and places nobody.
        self.loc = bool(loc_regions(user, tournament))
        #: Only the organizers pick the league committees, a junior exec does not.
        self.seats_committees = staff.everything
        self.places = self.organizer or self.loc
        self.all_leagues = list(tournament.leagues.all())
        self.leagues = [
            league for league in self.all_leagues if self.places or self.manages(league.league_type)
        ]
        self.opens = self.places or Cap.VOLUNTEERS_MANAGE in staff.caps()

    def own_row(self, person) -> bool:
        """Whether ``person`` is ``user``, whose group and roles somebody else decides."""
        return not self.staff.everything and person.user_id == self.user.pk

    def manages(self, sport: str) -> bool:
        return Cap.VOLUNTEERS_MANAGE in self.staff.caps(None, sport)

    def league(self, value: str):
        """The league of the tab ``value``, None for the others."""
        return next((league for league in self.leagues if str(league.pk) == value), None)

    def sport(self, value: str) -> str:
        """The sport of the tab ``value``: that of its league, or the whole sport it is for."""
        league = self.league(value)
        return league.league_type if league else sport_in(value)

    def tabs(self) -> list[tuple[str, str]]:
        """The groups ``user`` sees. A whole sport left with one league or none still has a tab
        while somebody is in it, or they would be on none."""
        tabs = group_choices(self.leagues)
        waiting = (
            self.tournament.people.filter(status=Person.Status.APPROVED)
            .exclude(group_sport="")
            .values_list("group_sport", flat=True)
        )
        left = [
            (sport_value(sport), f"{sport.label}, any league")
            for sport in SPORTS_ORDERED
            if sport in set(waiting)
            and sport_value(sport) not in dict(tabs)
            and (self.places or self.manages(sport))
        ]
        tabs = [*tabs[:-1], *left, tabs[-1]]
        return [*tabs, (NONE, NO_GROUP_LABEL)] if self.places else tabs

    def targets(self, value: str) -> list[tuple[str, str]]:
        """The groups ``user`` may move the people of the tab ``value`` to: all of them for who
        ``places`` people, for a committee those of the tab's sport."""
        if self.places:
            return group_choices(self.all_leagues)
        sport = self.sport(value)
        own = league_choices([league for league in self.leagues if league.league_type == sport])
        return own if any(target != value for target, _label in own) else []

    def givable(self, value: str) -> list[Role]:
        """The roles ``user`` gives the people of the group ``value``: the general ones, and in a
        league those of the league and of its sport, its committee's only for whoever
        ``seats_committees``. The people of a whole sport get the sport's roles."""
        roles = Role.objects.filter(tournament=self.tournament).select_related("league")
        general = roles.filter(league=None, sport="", permission="")
        if value == GENERAL:
            return in_role_order(general)
        sport = self.sport(value)
        if not sport or not (self.places or self.manages(sport)):
            return []
        of_league = roles.filter(league=None, sport=sport)
        if league := self.league(value):
            of_league |= roles.filter(league=league)
        if not self.places:
            of_league = of_league.filter(pk__in=assignable_roles(self.user, self.tournament))
        if not self.seats_committees:
            of_league = of_league.exclude(permission__endswith=".committee")
        return in_role_order([*of_league, *general])


def takes_back_here(role) -> bool:
    """Whether the Groups page may take ``role`` away. A referee or reviewer role takes matches
    or reviews with it, so those go on Everyone, which says so first."""
    return not role.is_referee and role.permission not in REVIEWER_ROLE_KEYS
