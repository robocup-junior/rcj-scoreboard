import pytest

from core.forms.volunteer import VolunteerForm, VolunteerRoleForm
from core.models import User, Volunteer
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerEventFactory,
    VolunteerFactory,
    VolunteerLeaguePreferenceFactory,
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


def test_two_league_choices_and_a_tick_list_of_roles(tournament, vocabulary):
    form = VolunteerForm(tournament=tournament)
    assert list(form.fields["league_choice_1"].queryset) == [
        vocabulary["rescue"],
        vocabulary["soccer"],
    ]
    assert set(form.fields["role_preferences"].queryset) == {
        vocabulary["maze"],
        vocabulary["referee"],
    }


def test_league_choices_only_offer_this_tournaments_leagues(tournament, vocabulary):
    foreign = LeagueFactory()
    form = VolunteerForm(tournament=tournament)
    assert foreign not in form.fields["league_choice_1"].queryset


def test_stored_preferences_preselect_the_form(tournament, vocabulary):
    volunteer = VolunteerFactory(tournament=tournament)
    VolunteerLeaguePreferenceFactory(volunteer=volunteer, league=vocabulary["soccer"], rank=1)
    VolunteerLeaguePreferenceFactory(volunteer=volunteer, league=vocabulary["rescue"], rank=2)
    VolunteerRolePreferenceFactory(volunteer=volunteer, role=vocabulary["maze"])
    VolunteerAssignmentFactory(volunteer=volunteer, role=vocabulary["referee"])
    volunteer.experience.add(vocabulary["event"])

    form = VolunteerForm(tournament=tournament, instance=volunteer)
    assert form.fields["league_choice_1"].initial == vocabulary["soccer"].pk
    assert form.fields["league_choice_2"].initial == vocabulary["rescue"].pk
    assert form.fields["role_preferences"].initial == [vocabulary["maze"].pk]
    assert form.fields["assigned_roles"].initial == [vocabulary["referee"].pk]
    assert form.fields["experience"].initial == [vocabulary["event"].pk]


def test_the_same_league_twice_is_rejected(tournament, vocabulary):
    data = _payload(
        league_choice_1=vocabulary["rescue"].pk, league_choice_2=vocabulary["rescue"].pk
    )
    form = VolunteerForm(data, tournament=tournament)
    assert not form.is_valid()
    assert "different league" in form.errors["league_choice_2"][0]


def test_several_role_preferences_can_be_ticked(tournament, vocabulary):
    line = VolunteerRoleFactory(
        tournament=tournament, league=vocabulary["rescue"], name="Line Judge"
    )
    data = _payload(
        league_choice_1=vocabulary["rescue"].pk,
        league_choice_2=vocabulary["soccer"].pk,
        role_preferences=[vocabulary["maze"].pk, line.pk, vocabulary["referee"].pk],
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert {p.role for p in volunteer.role_preferences.all()} == {
        vocabulary["maze"],
        line,
        vocabulary["referee"],
    }


def test_a_role_outside_the_picked_leagues_is_rejected(tournament, vocabulary):
    data = _payload(
        league_choice_1=vocabulary["rescue"].pk,
        role_preferences=[vocabulary["referee"].pk],  # Soccer, which was not picked
    )
    form = VolunteerForm(data, tournament=tournament)
    assert not form.is_valid()
    assert "Pick the league first" in form.errors["role_preferences"][0]


def test_general_roles_can_be_ticked_without_any_league(tournament, vocabulary):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    form = VolunteerForm(_payload(role_preferences=[desk.pk]), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert [p.role for p in volunteer.role_preferences.all()] == [desk]


def test_role_checkboxes_are_grouped_by_league(tournament, vocabulary):
    desk = VolunteerRoleFactory(tournament=tournament, league=None, name="Desk")
    groups = VolunteerForm(tournament=tournament).role_pref_groups()
    assert [group["league_pk"] for group in groups] == [
        vocabulary["rescue"].pk,
        vocabulary["soccer"].pk,
        "",
    ]
    assert groups[-1]["label"] == "General roles"
    assert len(groups[-1]["boxes"]) == 1 and desk.name in str(groups[-1]["boxes"][0].data)


def test_a_first_choice_alone_is_enough(tournament, vocabulary):
    data = _payload(
        league_choice_1=vocabulary["rescue"].pk, role_preferences=[vocabulary["maze"].pk]
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert [(p.rank, p.league) for p in volunteer.league_preferences.all()] == [
        (1, vocabulary["rescue"])
    ]
    assert [p.role for p in volunteer.role_preferences.all()] == [vocabulary["maze"]]


def test_a_second_choice_without_a_first_becomes_the_first(tournament, vocabulary):
    """The host left the top select empty; storing rank 2 with no rank 1 would be odd."""
    data = _payload(league_choice_2=vocabulary["soccer"].pk)
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert [(p.rank, p.league) for p in volunteer.league_preferences.all()] == [
        (1, vocabulary["soccer"])
    ]


def test_sync_related_writes_creates_updates_and_removals(tournament, vocabulary):
    data = _payload(
        experience=[vocabulary["event"].pk],
        assigned_roles=[vocabulary["maze"].pk],
        league_choice_1=vocabulary["rescue"].pk,
        league_choice_2=vocabulary["soccer"].pk,
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert [(p.rank, p.league.name) for p in volunteer.league_preferences.all()] == [
        (1, "Rescue"),
        (2, "Soccer"),
    ]

    # Swapping the two choices must not trip the (volunteer, rank) unique constraint.
    swapped = _payload(
        assigned_roles=[vocabulary["referee"].pk],
        league_choice_1=vocabulary["soccer"].pk,
        league_choice_2=vocabulary["rescue"].pk,
    )
    form = VolunteerForm(swapped, tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    _save(form)
    assert [(p.rank, p.league.name) for p in volunteer.league_preferences.all()] == [
        (1, "Soccer"),
        (2, "Rescue"),
    ]
    assert [a.role.name for a in volunteer.assignments.all()] == ["Referee"]
    assert list(volunteer.experience.all()) == []


def test_clearing_every_select_removes_the_preferences(tournament, vocabulary):
    volunteer = VolunteerFactory(tournament=tournament, email="ada@example.org")
    VolunteerLeaguePreferenceFactory(volunteer=volunteer, league=vocabulary["rescue"], rank=1)

    form = VolunteerForm(_payload(), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    _save(form)
    assert volunteer.league_preferences.count() == 0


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
