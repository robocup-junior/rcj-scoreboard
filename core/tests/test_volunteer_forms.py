import pytest

from core.forms.volunteer import VolunteerForm, VolunteerRoleCreateForm, VolunteerRoleForm
from core.models import StaffGrant, User, Volunteer, VolunteerRole
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def vocabulary(tournament):
    rescue = LeagueFactory(tournament=tournament, name="Rescue", abbrev="RES", order=1)
    soccer = LeagueFactory(tournament=tournament, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": VolunteerRoleFactory(tournament=tournament, league=rescue, name="Maze Judge"),
        "timekeeper": VolunteerRoleFactory(tournament=tournament, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tournament, name="RoboCup Bordeaux", year=2023),
    }


def _payload(**overrides):
    return {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.org",
        "gender": "female",
        "age": "31",
        "country": "GB",
        "english_proficiency": "native",
        "notes": "",
        **overrides,
    }


def _save(form, instance=None):
    volunteer = form.save()
    form.sync_related(volunteer, granted_by=UserFactory())
    return volunteer


def test_assigned_roles_offer_built_in_roles_first_then_this_tournaments_custom_roles(
    tournament, vocabulary
):
    VolunteerRoleFactory(league=None, name="Foreign")
    choices = VolunteerForm(tournament=tournament).fields["assigned_roles"].choices
    tokens = [token for token, _ in choices]
    assert tokens[: len(ROLES)] == list(ROLES)
    assert tokens[len(ROLES) :] == [str(vocabulary["maze"].pk), str(vocabulary["timekeeper"].pk)]
    assert "Foreign" not in [label for _, label in choices]


def test_stored_values_preselect_the_form(tournament, vocabulary):
    volunteer = VolunteerFactory(tournament=tournament, preferences="Maze judge please")
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["timekeeper"])
    volunteer.experience.add(vocabulary["event"])

    form = VolunteerForm(tournament=tournament, instance=volunteer)
    assert form.fields["assigned_roles"].initial == [str(vocabulary["timekeeper"].pk)]
    assert form.fields["experience"].initial == [vocabulary["event"].pk]
    assert form["preferences"].value() == "Maze judge please"


def test_preferences_are_free_text_and_assignments_are_saved(tournament, vocabulary):
    data = _payload(
        preferences="Maze judge first, else anything with robots",
        experience=[vocabulary["event"].pk],
        assigned_roles=[str(vocabulary["maze"].pk)],
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    volunteer.refresh_from_db()
    assert volunteer.preferences == "Maze judge first, else anything with robots"
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]
    assert list(volunteer.experience.all()) == [vocabulary["event"]]

    swapped = _payload(assigned_roles=[str(vocabulary["timekeeper"].pk)])
    form = VolunteerForm(swapped, tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    _save(form)
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["timekeeper"]]
    assert list(volunteer.experience.all()) == []


def test_an_unknown_role_token_is_rejected(tournament, vocabulary):
    foreign = VolunteerRoleFactory(league=None, name="Foreign")
    for token in (str(foreign.pk), "rescue.nobody"):
        form = VolunteerForm(_payload(assigned_roles=[token]), tournament=tournament)
        assert not form.is_valid()
        assert form.errors["assigned_roles"]


def test_role_checkboxes_are_grouped_built_in_then_general_then_leagues(tournament, vocabulary):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    groups = VolunteerForm(tournament=tournament).assigned_role_groups()
    assert [group["label"] for group in groups] == [
        "Built-in roles",
        "General roles",
        "RES · Rescue",
        "SOC · Soccer",
    ]
    assert len(groups[1]["boxes"]) == 1 and desk.name in str(groups[1]["boxes"][0].data)


def test_league_type_is_a_plain_choice_that_can_be_left_unset(tournament, vocabulary):
    form = VolunteerForm(tournament=tournament)
    assert form.fields["league_type"].choices[0] == ("", "— not set —")

    form = VolunteerForm(_payload(league_type="onstage"), tournament=tournament)
    assert form.is_valid(), form.errors
    assert _save(form).league_type == "onstage"

    volunteer = Volunteer.objects.get(tournament=tournament)
    form = VolunteerForm(_payload(league_type=""), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    assert _save(form).league_type == ""

    form = VolunteerForm(_payload(league_type="curling"), tournament=tournament, instance=volunteer)
    assert not form.is_valid()
    assert form.errors["league_type"]


def test_a_staff_role_needs_a_login_account(tournament):
    form = VolunteerForm(_payload(assigned_roles=["rescue.judge"]), tournament=tournament)
    assert not form.is_valid()
    assert "Rescue judge" in form.errors["link_account"][0]

    form = VolunteerForm(
        _payload(assigned_roles=["rescue.judge"], link_account="on"), tournament=tournament
    )
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert StaffGrant.objects.filter(
        tournament=tournament, user=volunteer.user, role="rescue.judge"
    ).exists()


def test_link_account_without_an_email_is_an_error(tournament):
    form = VolunteerForm(_payload(email="", link_account="on"), tournament=tournament)
    assert not form.is_valid()
    assert "Add an email address first" in form.errors["link_account"][0]


def test_link_account_reuses_an_existing_account_case_insensitively(tournament):
    existing = UserFactory(email="ada@example.org")
    form = VolunteerForm(
        _payload(email="ADA@example.ORG", link_account="on"), tournament=tournament
    )
    assert form.is_valid(), form.errors
    assert form.save().user == existing


def test_link_account_creates_the_account_when_absent(tournament):
    form = VolunteerForm(_payload(link_account="on"), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = form.save()
    assert volunteer.user == User.objects.get(email="ada@example.org")


def test_unchecking_link_account_unlinks(tournament):
    volunteer = VolunteerFactory(
        tournament=tournament, email="ada@example.org", user=UserFactory(email="ada@example.org")
    )
    form = VolunteerForm(_payload(), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    saved = _save(form)
    assert saved.user is None
    saved.refresh_from_db()
    assert saved.user is None


def test_unlinking_with_the_staff_roles_unticked_removes_the_grant(tournament):
    account = UserFactory(email="ada@example.org")
    volunteer = VolunteerFactory(tournament=tournament, email="ada@example.org", user=account)
    StaffGrant.objects.create(user=account, tournament=tournament, role="rescue.judge")

    form = VolunteerForm(_payload(assigned_roles=[]), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    saved = _save(form)

    saved.refresh_from_db()
    assert saved.user is None
    assert not StaffGrant.objects.filter(tournament=tournament, user=account).exists()


def test_an_email_or_id_differing_only_in_case_from_an_existing_volunteer_is_rejected(
    tournament,
):
    VolunteerFactory(tournament=tournament, email="Ada@Example.org", external_id="AB")
    form = VolunteerForm(_payload(email="ada@example.org", external_id="ab"), tournament=tournament)
    assert not form.is_valid()
    assert form.errors["email"]
    assert form.errors["external_id"]


def test_editing_a_linked_volunteers_email_keeps_their_account_and_grants(tournament):
    account = UserFactory(email="ada@example.org")
    volunteer = VolunteerFactory(tournament=tournament, email="ada@example.org", user=account)
    StaffGrant.objects.create(user=account, tournament=tournament, role="rescue.judge")

    form = VolunteerForm(
        _payload(
            email="ada.lovelace@example.org", link_account="on", assigned_roles=["rescue.judge"]
        ),
        tournament=tournament,
        instance=volunteer,
    )
    assert form.is_valid(), form.errors
    saved = _save(form)

    assert saved.email == "ada.lovelace@example.org"
    assert saved.user == account
    assert not User.objects.filter(email="ada.lovelace@example.org").exists()
    assert StaffGrant.objects.filter(
        tournament=tournament, user=account, role="rescue.judge"
    ).exists()


def test_one_account_cannot_back_two_volunteers_in_one_tournament(tournament):
    account = UserFactory(email="ada@example.org")
    VolunteerFactory(tournament=tournament, email="other@example.org", user=account)

    form = VolunteerForm(_payload(link_account="on"), tournament=tournament)
    assert not form.is_valid()
    assert "already linked" in form.errors["link_account"][0]


def test_duplicate_email_in_one_tournament_is_a_form_error(tournament):
    VolunteerFactory(tournament=tournament, email="ada@example.org")
    form = VolunteerForm(_payload(), tournament=tournament)
    assert not form.is_valid()
    assert form.errors["email"]


def test_same_email_in_another_tournament_is_allowed(tournament):
    VolunteerFactory(tournament=TournamentFactory(), email="ada@example.org")
    form = VolunteerForm(_payload(), tournament=tournament)
    assert form.is_valid(), form.errors
    assert Volunteer.objects.filter(tournament=tournament).count() == 0
    assert form.save().tournament == tournament


def test_email_is_stored_lowercased(tournament):
    form = VolunteerForm(_payload(email="Ada@Example.ORG"), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = form.save()
    volunteer.refresh_from_db()
    assert volunteer.email == "ada@example.org"


def test_role_form_offers_the_tournament_leagues_and_allows_a_general_role(tournament, vocabulary):
    foreign_league = LeagueFactory()
    form = VolunteerRoleForm(tournament=tournament)
    assert list(form.fields["league"].queryset) == [vocabulary["rescue"], vocabulary["soccer"]]
    assert foreign_league not in form.fields["league"].queryset

    form = VolunteerRoleForm({"name": "Desk", "position": 0}, tournament=tournament)
    assert form.is_valid(), form.errors
    role = form.save()
    assert role.league is None
    assert role.tournament == tournament


def test_role_form_rejects_a_duplicate_name_in_the_same_league(tournament, vocabulary):
    form = VolunteerRoleForm(
        {"league": vocabulary["rescue"].pk, "name": "Maze Judge", "position": 0},
        tournament=tournament,
    )
    assert not form.is_valid()


def _create_roles(tournament, **data):
    form = VolunteerRoleCreateForm({"position": 0, **data}, tournament=tournament)
    return form, (form.save() if form.is_valid() else None)


def test_one_name_ticked_across_leagues_creates_a_role_per_league(tournament, vocabulary):
    form, roles = _create_roles(
        tournament,
        name="Judge",
        leagues=[vocabulary["rescue"].pk, vocabulary["soccer"].pk],
    )
    assert roles is not None, form.errors
    assert sorted(role.label for role in roles) == ["RES Judge", "SOC Judge"]
    assert {role.league for role in roles} == {vocabulary["rescue"], vocabulary["soccer"]}


def test_no_league_ticked_creates_one_general_role(tournament, vocabulary):
    form, roles = _create_roles(tournament, name="  Desk  ")
    assert roles is not None, form.errors
    assert [(role.league, role.name, role.label) for role in roles] == [(None, "Desk", "Desk")]


def test_a_clash_in_any_ticked_league_creates_nothing(tournament, vocabulary):
    before = VolunteerRole.objects.count()
    form, roles = _create_roles(
        tournament,
        name="Maze Judge",
        leagues=[vocabulary["rescue"].pk, vocabulary["soccer"].pk],
    )
    assert roles is None
    assert "already exists in: RES" in form.errors["leagues"][0]
    assert VolunteerRole.objects.count() == before


def test_a_duplicate_general_role_is_rejected(tournament, vocabulary):
    VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    form, roles = _create_roles(tournament, name="Desk")
    assert roles is None
    assert form.errors["name"]


def test_role_create_only_offers_this_tournaments_leagues(tournament, vocabulary):
    foreign = LeagueFactory()
    form, roles = _create_roles(tournament, name="Judge", leagues=[foreign.pk])
    assert roles is None
    assert form.errors["leagues"]


def test_a_custom_role_cannot_take_a_built_in_roles_name(tournament, vocabulary):
    form, roles = _create_roles(tournament, name="rescue judge")
    assert roles is None
    assert "built-in" in form.errors["name"][0]

    role = vocabulary["maze"]
    form = VolunteerRoleForm(
        {"league": role.league_id, "name": "Scorekeeper", "position": 0},
        instance=role,
        tournament=tournament,
    )
    assert not form.is_valid()
    assert "built-in" in form.errors["name"][0]


def test_role_form_offers_every_built_in_role_to_replace_a_custom_one(tournament, vocabulary):
    form = VolunteerRoleForm(tournament=tournament, instance=vocabulary["maze"])
    keys = [key for key, _ in form.fields["merge_into"].choices]
    assert keys == ["", *ROLES]
