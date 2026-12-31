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

from django.db.models import Q
from django.utils.translation import gettext

from core.people.approvers import loc_regions
from core.people.default_roles import in_role_order
from core.people.group_sport import GENERAL, wished_groups
from core.people.models import Role
from core.people.service import assignable_roles
from core.roles import REVIEWER_ROLE_KEYS, Cap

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
    return GENERAL if person.general_volunteer else ""


def group_label(person) -> str:
    if person.group_league_id:
        return person.group_league.name
    return general_volunteers() if person.general_volunteer else ""


def group_choices(leagues) -> list[tuple[str, str]]:
    """``(value, label)`` of every group: ``leagues`` in their order, then General Volunteers."""
    return [*((str(league.pk), league.name) for league in leagues), (GENERAL, general_volunteers())]


def chosen_groups(person, leagues) -> list[str]:
    """The picker values of where ``person`` would like to help: as they answered, else (not
    asked) the groups their wishes name."""
    chosen = person.preferred_groups or wished_groups(person, leagues)
    return [value for value, _ in group_choices(leagues) if value in chosen]


def suggested_group(person, leagues) -> str:
    """The group an approval starts with: the one ``person`` is in, else the one they chose. With
    several, that of their best wish they also chose, else ``""``: the approver picks."""
    if value := group_value(person):
        return value
    chosen = chosen_groups(person, leagues)
    if len(chosen) == 1:
        return chosen[0]
    return next((value for value in wished_groups(person, leagues) if value in chosen), "")


def first_league(person, leagues) -> str:
    """The league an exec sends ``person``'s application to first: the suggested one, else the
    first in the list of the leagues they chose; ``""`` for someone who chose none."""
    names = {str(league.pk) for league in leagues}
    chosen = [suggested_group(person, leagues), *chosen_groups(person, leagues)]
    return next((value for value in chosen if value in names), "")


def set_group(person, value: str, leagues) -> bool:
    """Put ``person`` in the group ``value`` names; False, and nothing saved, when it is none of
    ``leagues`` nor General Volunteers."""
    league = next((league for league in leagues if str(league.pk) == value), None)
    if league is None and value != GENERAL:
        return False
    person.group_league, person.general_volunteer = league, league is None
    person.save(update_fields=["group_league", "general_volunteer"])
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
        return people.filter(group_league=None, general_volunteer=False)
    if value == GENERAL:
        return people.filter(general_volunteer=True)
    return people.filter(group_league=value)


class GroupRights:
    """What ``user`` does on the Groups page. Organizers and the LOC of a region see and
    fill every group (``places``); a league committee sees its leagues and General Volunteers.
    Nobody but an organizer changes their own row (:meth:`own_row`)."""

    def __init__(self, user, tournament, staff):
        self.user, self.tournament, self.staff = user, tournament, staff
        self.organizer = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps()
        #: A LOC group without a region gives and places nobody.
        self.loc = bool(loc_regions(user, tournament))
        #: Only the organizers pick the league committees.
        self.seats_committees = self.organizer
        self.places = self.organizer or self.loc
        self.all_leagues = list(tournament.leagues.all())
        self.leagues = [
            league for league in self.all_leagues if self.places or self.manages(league.league_type)
        ]
        self.opens = self.places or Cap.VOLUNTEERS_MANAGE in staff.caps()

    def own_row(self, person) -> bool:
        """Whether ``person`` is ``user``, whose group and roles somebody else decides."""
        return not self.organizer and person.user_id == self.user.pk

    def manages(self, sport: str) -> bool:
        return Cap.VOLUNTEERS_MANAGE in self.staff.caps(None, sport)

    def gives_in(self, league) -> bool:
        """Whether ``user`` gives the roles of ``league``: its committee, the organizers and the
        LOC do."""
        return self.places or self.manages(league.league_type)

    def league(self, value: str):
        """The league of the tab ``value``, None for the others."""
        return next((league for league in self.leagues if str(league.pk) == value), None)

    def tabs(self) -> list[tuple[str, str]]:
        tabs = group_choices(self.leagues)
        return [*tabs, (NONE, NO_GROUP_LABEL)] if self.places else tabs

    def givable(self, value: str) -> list[Role]:
        """The roles ``user`` gives the people of the group ``value``: the general ones, and in a
        league those of the league and of its sport, its committee's only for whoever
        ``seats_committees``."""
        roles = Role.objects.filter(tournament=self.tournament).select_related("league")
        if not self.places:  # it writes to everyone, which a committee may not do
            roles = roles.filter(emails_volunteers=False)
        general = roles.filter(league=None, sport="", permission="")
        if value == GENERAL:
            return in_role_order(general)
        league = self.league(value)
        if league is None or not self.gives_in(league):
            return []
        of_league = roles.filter(Q(league=league) | Q(league=None, sport=league.league_type))
        if not self.places:
            of_league = of_league.filter(pk__in=assignable_roles(self.user, self.tournament))
        if not self.seats_committees:
            of_league = of_league.exclude(permission__endswith=".committee")
        return in_role_order([*of_league, *general])


def takes_back_here(role) -> bool:
    """Whether the Groups page may take ``role`` away. A referee or reviewer role takes matches
    or reviews with it, so those go on Everyone, which says so first."""
    return not role.is_referee and role.permission not in REVIEWER_ROLE_KEYS


def in_leagues(queryset, leagues):
    """A league's people: who holds one of its roles, and its referees."""
    return queryset.filter(
        Q(assignments__role__league__in=leagues)
        | Q(referee__league_eligibilities__league__in=leagues)
    )
