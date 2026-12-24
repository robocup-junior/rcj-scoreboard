"""One path to give and take roles (``core.people.service``): who may assign which role, who may edit
roles, linking people to their account, and the built-in roles on the role pages."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from core.forms.volunteer import VolunteerRoleCreateForm, VolunteerRoleForm
from core.models import League, Person, Role, RoleAssignment, TournamentMembership
from core.people.builtin_roles import ensure_builtin_roles
from core.people.default_roles import default_roles_for
from core.people.role_edit import may_edit_role
from core.people.role_tokens import assign_roles
from core.people.service import (
    assign_role,
    assignable_roles,
    link_people,
    may_edit_roles,
    permission_role,
    referee_role,
    set_status,
    take_role,
    unassign_role,
)
from core.roles import ROLES, Sport
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from documents.models import Reviewer, sync_reviewer_rows
from soccer.models import Referee
from tests.facets import facet, run_facets
from tests.helpers import give_permission, unchanged_post

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


@pytest.fixture
def soccer_chair(tournament):
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    return user


@pytest.fixture
def person(tournament):
    return PersonFactory(tournament=tournament)


def _referee_role(tournament):
    return Role.objects.get(tournament=tournament, is_referee=True)


# -- the gate -----------------------------------------------------------------------


def facet_committee_cannot_assign_committee_role(tournament, soccer_chair, person):
    committee = permission_role(tournament, "soccer.committee")

    with pytest.raises(PermissionDenied):
        assign_role(person, committee, by=soccer_chair)
    assert not RoleAssignment.objects.filter(person=person, role=committee).exists()


def facet_committee_cannot_assign_role_of_other_sport(tournament, soccer_chair, person):
    rescue_league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    for role in (
        permission_role(tournament, "rescue.judge"),
        RoleFactory(tournament=tournament, league=rescue_league, name="Maze judge"),
        RoleFactory(tournament=tournament, sport="rescue", name="Rescue helper"),
    ):
        with pytest.raises(PermissionDenied):
            assign_role(person, role, by=soccer_chair)
    assert not person.assignments.exists()


def facet_committee_can_assign_the_referee_role_in_own_sport(tournament, soccer_chair, person):
    referee = referee_role(tournament)

    assert assign_role(person, referee, by=soccer_chair) is True
    assert assign_role(person, referee, by=soccer_chair) is False
    assignment = RoleAssignment.objects.get(person=person, role=referee)
    assert assignment.granted_by == soccer_chair
    assert person.referee.active


def facet_the_referee_role_is_a_plain_role_without_permission(tournament):
    referee = Role.objects.get(tournament=tournament, is_referee=True)

    assert referee == referee_role(tournament)
    assert ensure_builtin_roles(tournament)["Soccer: Referee"] == referee
    assert (referee.name, referee.sport, referee.league) == ("Soccer: Referee", "soccer", None)
    assert referee.permission == ""
    # Never a default role: a decider gives it by hand.
    assert referee not in tournament.default_roles.all()
    tournament.default_roles.add(referee)
    assert referee not in default_roles_for(tournament, self_added=False)


def facet_giving_the_referee_role_makes_a_referee_without_capabilities(tournament, soccer_chair):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, status=Person.Status.APPLIED)

    assign_role(person, referee_role(tournament), by=soccer_chair)

    person.refresh_from_db()
    assert person.status == Person.Status.APPLIED  # no permission set: no approval
    assert person.referee.active
    assert list(person.referee.league_eligibilities.values_list("league", flat=True)) == [league.pk]
    assert not staff_snapshot(user, tournament).caps(None, Sport.SOCCER)


def facet_a_referee_role_the_page_showed_and_another_tab_took_is_not_given_back(
    tournament, host, person
):
    referee = referee_role(tournament)
    assign_role(person, referee, by=host)
    shown = {str(referee.pk)}  # the page showed it held
    take_role(person, referee)  # another tab takes it, and the record with it

    assign_roles(person, [str(referee.pk)], by=host, shown=shown)

    assert not RoleAssignment.objects.filter(person=person, role=referee).exists()
    assert not Referee.objects.filter(person=person).exists()


def facet_committee_assigns_own_sport_and_general_roles_without_permission(
    tournament, soccer_chair
):
    soccer_league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    own = RoleFactory(tournament=tournament, league=soccer_league, name="Field helper")
    general = RoleFactory(tournament=tournament, name="Registration desk")

    roles = set(assignable_roles(soccer_chair, tournament))

    assert {own, general, _referee_role(tournament)} <= roles
    assert {role.permission for role in roles if role.permission} == {
        key for key, preset in ROLES.items() if preset.sport == "soccer" and not preset.committee
    }


def facet_organizer_can_assign_every_role(tournament, host, person):
    RoleFactory(tournament=tournament, name="Registration desk")
    every = set(Role.objects.filter(tournament=tournament))

    assert set(assignable_roles(host, tournament)) == every
    for role in every:
        assert assign_role(person, role, by=host) is True
    assert person.assignments.count() == len(every)


def facet_nobody_else_assigns_anything(tournament, person):
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    general = RoleFactory(tournament=tournament, name="Registration desk")

    assert not assignable_roles(judge, tournament).exists()
    with pytest.raises(PermissionDenied):
        assign_role(person, general, by=judge)


def facet_a_role_of_another_tournament_is_refused(tournament, host, person):
    foreign = RoleFactory(tournament=TournamentFactory(), name="Desk")

    with pytest.raises(PermissionDenied):
        assign_role(person, foreign, by=host)


def facet_unassign_role_has_the_same_gate(tournament, host, soccer_chair, person):
    committee = permission_role(tournament, "soccer.committee")
    assign_role(person, committee, by=host)

    with pytest.raises(PermissionDenied):
        unassign_role(person, committee, by=soccer_chair)
    assert unassign_role(person, committee, by=host) is True
    assert unassign_role(person, committee, by=host) is False


def facet_taking_the_last_permission_keeps_the_approved_person(tournament, host, person):
    judge = permission_role(tournament, "rescue.judge")
    assign_role(person, judge, by=host)

    unassign_role(person, judge, by=host)

    person.refresh_from_db()
    assert person.status == Person.Status.APPROVED


def facet_committee_edits_only_its_sports_roles(tournament, host, soccer_chair):
    rescue_chair = UserFactory()
    give_permission(rescue_chair, tournament, "rescue.committee")
    admin = UserFactory(is_superuser=True)
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    field_lead = RoleFactory(tournament=tournament, sport="rescue", name="Field lead")

    assert may_edit_role(host, tournament, scorer)
    assert may_edit_role(admin, tournament, field_lead)
    assert may_edit_role(soccer_chair, tournament, scorer)
    assert not may_edit_role(soccer_chair, tournament, field_lead)
    assert may_edit_role(rescue_chair, tournament, field_lead)
    assert not may_edit_role(UserFactory(), tournament, scorer)
    assert not may_edit_roles(soccer_chair, tournament)


# -- linking people to their account ------------------------------------------------


def facet_link_people_links_all_tournaments_once(tournament):
    other = TournamentFactory()
    first = PersonFactory(tournament=tournament, email="Ada@Example.org")
    second = PersonFactory(tournament=other, email="ada@example.ORG")
    stranger = PersonFactory(tournament=tournament, email="grace@example.org")
    user = UserFactory(email="ada@example.org")

    linked = link_people(user)

    assert {person.pk for person in linked} == {first.pk, second.pk}
    for person in (first, second):
        person.refresh_from_db()
        assert person.user == user
    stranger.refresh_from_db()
    assert stranger.user is None
    assert link_people(user) == []


def facet_link_people_skips_a_tournament_where_the_account_has_a_person(tournament):
    user = UserFactory(email="ada@example.org")
    PersonFactory(tournament=tournament, user=user, email="")
    unlinked = PersonFactory(tournament=tournament, email="ada@example.org")

    assert link_people(user) == []
    unlinked.refresh_from_db()
    assert unlinked.user is None


def facet_reviewer_assigned_before_first_sign_in_gets_reviewer_rows_on_link(tournament, host):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    person = PersonFactory(tournament=tournament, email="rev@example.org")
    assign_role(person, permission_role(tournament, "rescue.reviewer"), by=host)
    assert not Reviewer.objects.exists()  # no account yet: no rows

    user = UserFactory(email="rev@example.org")
    link_people(user)

    assert list(Reviewer.objects.values_list("user", "league")) == [(user.pk, league.pk)]


def facet_approving_gives_reviewer_rows_and_declining_takes_them(tournament, host):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, status=Person.Status.APPLIED)
    # Written as an applicant (a migrated grant): it gives nothing until they are approved.
    RoleAssignmentFactory(person=person, role=permission_role(tournament, "rescue.reviewer"))
    sync_reviewer_rows(person, permission_role(tournament, "rescue.reviewer"))
    assert not Reviewer.objects.exists()

    set_status(person, Person.Status.APPROVED, by=host)
    assert list(Reviewer.objects.values_list("user", "league")) == [(user.pk, league.pk)]

    set_status(person, Person.Status.DECLINED, by=host)
    assert not Reviewer.objects.exists()
    person.refresh_from_db()
    assert person.decided_by == host


def facet_giving_a_permission_approves_the_person_and_their_reviewer_rows_follow(tournament, host):
    for status in [Person.Status.APPLIED, Person.Status.DECLINED]:
        with facet((status,)):
            league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE)
            person = PersonFactory(tournament=tournament, status=status)

            assign_roles(person, ["rescue.reviewer"], by=host)

            person.refresh_from_db()
            assert (person.status, person.decided_by) == (Person.Status.APPROVED, host)
            assert list(Reviewer.objects.values_list("user", "league")) == [
                (person.user_id, league.pk)
            ]


def facet_a_role_without_a_permission_leaves_an_applicant_waiting(tournament, host):
    person = PersonFactory(tournament=tournament, status=Person.Status.APPLIED)

    assign_role(person, RoleFactory(tournament=tournament, name="Desk"), by=host)

    person.refresh_from_db()
    assert person.status == Person.Status.APPLIED


# -- the role pages -----------------------------------------------------------------


def _role_post(**data):
    return {"name": "Helper", "position": 0, "league": "", "sport": "", **data}


def facet_a_league_role_moved_to_no_league_takes_the_picked_sport(tournament):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    role = RoleFactory(tournament=tournament, league=league, name="Helper")

    form = VolunteerRoleForm(_role_post(), instance=role, tournament=tournament)
    assert form.is_valid(), form.errors
    form.save()
    role.refresh_from_db()
    assert (role.league, role.sport) == (None, "")

    form = VolunteerRoleForm(_role_post(sport="rescue"), instance=role, tournament=tournament)
    assert form.is_valid(), form.errors
    form.save()
    role.refresh_from_db()
    assert role.sport == "rescue"


def facet_a_league_role_takes_its_leagues_sport_whatever_is_posted(tournament):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    role = RoleFactory(tournament=tournament, name="Helper")

    form = VolunteerRoleForm(
        _role_post(league=league.pk, sport="rescue"), instance=role, tournament=tournament
    )
    assert form.is_valid(), form.errors
    form.save()
    role.refresh_from_db()
    assert (role.league, role.sport) == (league, "soccer")


def facet_a_new_general_role_may_have_a_sport(tournament):
    form = VolunteerRoleCreateForm(
        {"name": "Field crew", "position": 0, "sport": "soccer"}, tournament=tournament
    )
    assert form.is_valid(), form.errors
    [role] = form.save()
    assert (role.league, role.sport) == (None, "soccer")


def facet_a_role_may_not_take_a_built_in_roles_label(tournament):
    for name in ["Soccer: Robot inspector", "referee"]:
        with facet((name,)):
            role = RoleFactory(tournament=tournament, name="Helper")

            form = VolunteerRoleForm(_role_post(name=name), instance=role, tournament=tournament)
            assert "name" in form.errors
            form = VolunteerRoleCreateForm({"name": name, "position": 0}, tournament=tournament)
            assert "name" in form.errors


def facet_a_role_may_not_take_a_renamed_built_in_roles_name(tournament):
    judge = permission_role(tournament, "rescue.judge")
    judge.name = "Maze boss"
    judge.save()
    role = RoleFactory(tournament=tournament, name="Helper")

    form = VolunteerRoleForm(_role_post(name="maze boss"), instance=role, tournament=tournament)
    assert "name" in form.errors


def facet_the_referee_role_is_renamed_but_never_moved_or_deleted(client, tournament, host):
    referee = _referee_role(tournament)
    assert referee.name == "Soccer: Referee"
    client.force_login(host)
    kwargs = {"slug": tournament.slug, "pk": referee.pk}

    form = client.get(reverse("tournament:role_edit", kwargs=kwargs)).context["form"]
    assert {field.name for field in form.visible_fields()} == {
        "name",
        "position",
        "description",
        "acceptance_subject",
        "acceptance_body",
    }
    response = client.post(
        reverse("tournament:role_edit", kwargs=kwargs),
        {
            **unchanged_post(form),
            "name": "Soccer referee",
            "position": 3,
            "league": "",
            "sport": "rescue",
        },
    )
    assert response.status_code == 302
    referee.refresh_from_db()
    assert (referee.name, referee.sport, referee.is_referee) == ("Soccer referee", "soccer", True)

    delete = reverse("tournament:role_delete", kwargs=kwargs)
    assert client.get(delete).status_code == 404
    assert client.post(delete).status_code == 404
    assert Role.objects.filter(pk=referee.pk).exists()


def facet_the_referee_role_saves_under_its_own_name_but_no_other_role_takes_it(
    client, tournament, host
):
    referee = _referee_role(tournament)
    other = RoleFactory(tournament=tournament, name="Desk")
    client.force_login(host)
    url = reverse("tournament:role_edit", kwargs={"slug": tournament.slug, "pk": referee.pk})

    response = client.post(url, {"name": "Soccer: Referee", "position": 5})
    assert response.status_code == 302
    referee.refresh_from_db()
    assert (referee.name, referee.position) == ("Soccer: Referee", 5)

    taken = client.post(
        reverse("tournament:role_edit", kwargs={"slug": tournament.slug, "pk": other.pk}),
        {"name": "Soccer: Referee", "position": 0},
    )
    assert taken.status_code == 400 and "name" in taken.context["form"].errors


def facet_permission_roles_are_renamed_but_never_deleted_on_the_role_pages(
    client, tournament, host
):
    judge = permission_role(tournament, "rescue.judge")
    client.force_login(host)
    kwargs = {"slug": tournament.slug, "pk": judge.pk}

    edit = client.get(reverse("tournament:role_edit", kwargs=kwargs))
    assert edit.status_code == 200
    assert {field.name for field in edit.context["form"].visible_fields()} == {
        "name",
        "position",
        "description",
        "acceptance_subject",
        "acceptance_body",
    }
    assert client.post(reverse("tournament:role_delete", kwargs=kwargs)).status_code == 404


def facet_a_sport_page_shows_only_that_sports_and_general_roles(client, tournament):
    soccer = RoleFactory(tournament=tournament, sport="soccer", name="Field crew")
    rescue = RoleFactory(tournament=tournament, sport="rescue", name="Maze crew")
    general = RoleFactory(tournament=tournament, name="Registration desk")
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)

    response = client.get(reverse("rescue:people", kwargs={"slug": tournament.slug}))

    labels = {label for _group, rows in response.context["role_pick"] for _token, label in rows}
    assert {rescue.label, general.label} <= labels
    assert soccer.label not in labels
    assert _referee_role(tournament).label not in labels


def test_who_gives_and_takes_which_role_and_how_the_role_pages_name_them(
    tournament, soccer_chair, person, host, client
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_committee_cannot_assign_committee_role,
        facet_committee_cannot_assign_role_of_other_sport,
        facet_committee_can_assign_the_referee_role_in_own_sport,
        facet_the_referee_role_is_a_plain_role_without_permission,
        facet_giving_the_referee_role_makes_a_referee_without_capabilities,
        facet_a_referee_role_the_page_showed_and_another_tab_took_is_not_given_back,
        facet_committee_assigns_own_sport_and_general_roles_without_permission,
        facet_organizer_can_assign_every_role,
        facet_nobody_else_assigns_anything,
        facet_a_role_of_another_tournament_is_refused,
        facet_unassign_role_has_the_same_gate,
        facet_taking_the_last_permission_keeps_the_approved_person,
        facet_committee_edits_only_its_sports_roles,
        facet_link_people_links_all_tournaments_once,
        facet_link_people_skips_a_tournament_where_the_account_has_a_person,
        facet_reviewer_assigned_before_first_sign_in_gets_reviewer_rows_on_link,
        facet_approving_gives_reviewer_rows_and_declining_takes_them,
        facet_giving_a_permission_approves_the_person_and_their_reviewer_rows_follow,
        facet_a_role_without_a_permission_leaves_an_applicant_waiting,
        facet_a_league_role_moved_to_no_league_takes_the_picked_sport,
        facet_a_league_role_takes_its_leagues_sport_whatever_is_posted,
        facet_a_new_general_role_may_have_a_sport,
        facet_a_role_may_not_take_a_built_in_roles_label,
        facet_a_role_may_not_take_a_renamed_built_in_roles_name,
        facet_the_referee_role_is_renamed_but_never_moved_or_deleted,
        facet_the_referee_role_saves_under_its_own_name_but_no_other_role_takes_it,
        facet_permission_roles_are_renamed_but_never_deleted_on_the_role_pages,
        facet_a_sport_page_shows_only_that_sports_and_general_roles,
    )
