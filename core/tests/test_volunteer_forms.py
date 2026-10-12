import pytest

from core.forms.volunteer import VolunteerForm, VolunteerRoleCreateForm, VolunteerRoleForm
from core.models import User, Volunteer, VolunteerRole
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
    VolunteerRolePreferenceFactory,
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
        "referee": VolunteerRoleFactory(tournament=tournament, league=soccer, name="Referee"),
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
    form.sync_related(volunteer)
    return volunteer


def test_role_preferences_offer_this_tournaments_roles(tournament, vocabulary):
    VolunteerRoleFactory(league=None, name="Foreign")
    form = VolunteerForm(tournament=tournament)
    assert set(form.fields["role_preferences"].queryset) == {
        vocabulary["maze"],
        vocabulary["referee"],
    }


def test_stored_preferences_preselect_the_form_in_rank_order(tournament, vocabulary):
    volunteer = VolunteerFactory(tournament=tournament)
    VolunteerRolePreferenceFactory(volunteer=volunteer, role=vocabulary["referee"])
    VolunteerRolePreferenceFactory(volunteer=volunteer, role=vocabulary["maze"])
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["referee"])
    volunteer.experience.add(vocabulary["event"])

    form = VolunteerForm(tournament=tournament, instance=volunteer)
    assert form.fields["role_preferences"].initial == [
        vocabulary["referee"].pk,
        vocabulary["maze"].pk,
    ]
    assert (
        form.fields["role_order"].initial == f"{vocabulary['referee'].pk},{vocabulary['maze'].pk}"
    )
    assert form.fields["assigned_roles"].initial == [vocabulary["referee"].pk]
    assert form.fields["experience"].initial == [vocabulary["event"].pk]


def _ranked_roles(volunteer):
    return [(p.rank, p.role) for p in volunteer.role_preferences.all()]


def test_the_click_order_is_the_ranking(tournament, vocabulary):
    line = VolunteerRoleFactory(tournament=tournament, league=vocabulary["rescue"], name="Line")
    clicked = [vocabulary["referee"], vocabulary["maze"], line]
    data = _payload(
        role_preferences=[role.pk for role in clicked],
        role_order=",".join(str(role.pk) for role in clicked),
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    assert _ranked_roles(_save(form)) == list(enumerate(clicked, start=1))


def test_roles_missing_from_the_click_order_follow_in_page_order(tournament, vocabulary):
    """No JS: the order only knows the roles stored earlier; general roles sit last on the page."""
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    data = _payload(
        role_preferences=[desk.pk, vocabulary["maze"].pk, vocabulary["referee"].pk],
        # A stale entry (no longer ticked) and the one known wish.
        role_order=f"{vocabulary['maze'].pk + 999},{vocabulary['referee'].pk}",
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    assert _ranked_roles(_save(form)) == [
        (1, vocabulary["referee"]),
        (2, vocabulary["maze"]),
        (3, desk),
    ]


def test_reranking_and_clearing_preferences(tournament, vocabulary):
    data = _payload(
        role_preferences=[vocabulary["maze"].pk, vocabulary["referee"].pk],
        role_order=f"{vocabulary['maze'].pk},{vocabulary['referee'].pk}",
        experience=[vocabulary["event"].pk],
        assigned_roles=[vocabulary["maze"].pk],
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)

    # Swapping the two ranks must not trip the (volunteer, rank) unique constraint.
    swapped = _payload(
        role_preferences=[vocabulary["maze"].pk, vocabulary["referee"].pk],
        role_order=f"{vocabulary['referee'].pk},{vocabulary['maze'].pk}",
        assigned_roles=[vocabulary["referee"].pk],
    )
    form = VolunteerForm(swapped, tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    _save(form)
    assert _ranked_roles(volunteer) == [(1, vocabulary["referee"]), (2, vocabulary["maze"])]
    assert [a.role.name for a in volunteer.assignments.all()] == ["Referee"]
    assert list(volunteer.experience.all()) == []

    form = VolunteerForm(_payload(), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    _save(form)
    assert volunteer.role_preferences.count() == 0


def test_general_roles_can_be_preferred(tournament, vocabulary):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    form = VolunteerForm(_payload(role_preferences=[desk.pk]), tournament=tournament)
    assert form.is_valid(), form.errors
    assert _ranked_roles(_save(form)) == [(1, desk)]


def test_role_checkboxes_are_grouped_by_league_with_general_roles_last(tournament, vocabulary):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    groups = VolunteerForm(tournament=tournament).role_pref_groups()
    assert [group["label"] for group in groups] == [
        "RES · Rescue",
        "SOC · Soccer",
        "General roles",
    ]
    assert len(groups[-1]["boxes"]) == 1 and desk.name in str(groups[-1]["boxes"][0].data)


def test_league_type_defaults_to_auto_and_can_be_overridden(tournament, vocabulary):
    form = VolunteerForm(tournament=tournament)
    assert form.fields["league_type"].choices[0] == ("", "Auto (from 1st preferred role)")

    form = VolunteerForm(_payload(league_type="onstage"), tournament=tournament)
    assert form.is_valid(), form.errors
    assert _save(form).league_type == "onstage"

    form = VolunteerForm(_payload(league_type="curling"), tournament=tournament)
    assert not form.is_valid()
    assert form.errors["league_type"]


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
    assert form.save().user is None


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
