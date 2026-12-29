import re

import pytest

from core.forms.volunteer import VolunteerForm, VolunteerRoleCreateForm, VolunteerRoleForm
from core.models import TournamentMembership, User
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
)
from tests.facets import facet, run_facets
from tests.helpers import held_keys

pytestmark = pytest.mark.django_db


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


def _save(form):
    volunteer = form.save()
    # Saved by a host, who may grant every staff role, as on People.
    host = UserFactory()
    TournamentMembership.objects.create(
        user=host, tournament=volunteer.tournament, role=TournamentMembership.Role.HOST
    )
    form.sync_related(volunteer, granted_by=host)
    return volunteer


def facet_only_this_tournaments_custom_roles_are_offered_and_accepted(tournament, vocabulary):
    foreign = RoleFactory(league=None, name="Foreign")
    choices = VolunteerForm(tournament=tournament).fields["assigned_roles"].choices
    tokens = [token for _, group in choices for token, _ in group]
    assert tokens[: len(ROLES)] == list(ROLES), "built-in roles first"
    from core.people.service import referee_role

    # The referee role is a general role: its pk, before the tournament's custom roles.
    assert tokens[len(ROLES) :] == [
        str(referee_role(tournament).pk),
        str(vocabulary["maze"].pk),
        str(vocabulary["timekeeper"].pk),
    ]

    for token in (str(foreign.pk), "rescue.nobody"):
        form = VolunteerForm(_payload(assigned_roles=[token]), tournament=tournament)
        assert not form.is_valid()
        assert form.errors["assigned_roles"]


def facet_an_email_less_referee_saves_unchanged(tournament):
    """The referee role needs no e-mail (it grants nothing): an e-mail-less referee keeps it,
    and it may be ticked for an e-mail-less person. Only a staff role newly ticked needs the
    account."""
    from core.people.service import referee_by_name, referee_role

    person = referee_by_name(tournament, "Ada", "Lovelace").person
    token = str(referee_role(tournament).pk)
    form = VolunteerForm(
        _payload(email="", assigned_roles=[token]),
        tournament=tournament,
        instance=person,
    )
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert person.assignments.get().role.is_referee
    assert volunteer.user_id is None
    # A staff role newly ticked still needs the account.
    form = VolunteerForm(
        _payload(email="", assigned_roles=[token, "soccer.inspector"]),
        tournament=tournament,
        instance=person,
    )
    assert not form.is_valid() and "link_account" in form.errors


def facet_stored_values_preselect_the_form(tournament, vocabulary):
    volunteer = PersonFactory(
        tournament=tournament,
        preferences="Maze judge please",
        past_tournaments=[vocabulary["event"]],
    )
    RoleAssignmentFactory(person=volunteer, role=vocabulary["timekeeper"])

    form = VolunteerForm(tournament=tournament, instance=volunteer)
    assert form.fields["assigned_roles"].initial == [str(vocabulary["timekeeper"].pk)]
    assert form["past_tournaments"].value() == [vocabulary["event"]]
    assert form["preferences"].value() == "Maze judge please"


def facet_preferences_are_free_text_and_assignments_are_saved(tournament, vocabulary):
    data = _payload(
        preferences="Maze judge first, else anything with robots",
        past_tournaments=["volunteer|2023|RoboCup Bordeaux"],
        assigned_roles=[str(vocabulary["maze"].pk)],
    )
    form = VolunteerForm(data, tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    volunteer.refresh_from_db()
    assert volunteer.preferences == "Maze judge first, else anything with robots"
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["maze"]]
    assert volunteer.past_tournaments == [vocabulary["event"]]

    swapped = _payload(past_tournaments=[], assigned_roles=[str(vocabulary["timekeeper"].pk)])
    form = VolunteerForm(swapped, tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    _save(form)
    assert [a.role for a in volunteer.assignments.all()] == [vocabulary["timekeeper"]]
    assert volunteer.past_tournaments == []


def facet_league_type_can_be_left_unset_but_not_made_up(tournament):
    form = VolunteerForm(_payload(disciplines=["onstage"]), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert volunteer.league_type == "onstage"

    form = VolunteerForm(_payload(disciplines=[]), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    assert _save(form).league_type == ""

    form = VolunteerForm(
        _payload(disciplines=["curling"]), tournament=tournament, instance=volunteer
    )
    assert not form.is_valid()
    assert form.errors["disciplines"]


def facet_a_staff_role_needs_a_login_account(tournament):
    form = VolunteerForm(_payload(assigned_roles=["rescue.judge"]), tournament=tournament)
    assert not form.is_valid()
    assert "link_account" in form.errors

    form = VolunteerForm(
        _payload(assigned_roles=["rescue.judge"], link_account="on"), tournament=tournament
    )
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert held_keys(tournament, volunteer.user) == {"rescue.judge"}


def facet_link_account_without_an_email_is_an_error(tournament):
    form = VolunteerForm(_payload(email="", link_account="on"), tournament=tournament)
    assert not form.is_valid()
    assert "link_account" in form.errors


def facet_link_account_reuses_or_creates_the_account_case_insensitively(tournament):
    for exists in [True, False]:
        with facet((exists,)):
            existing = UserFactory(email="ada@example.org") if exists else None
            form = VolunteerForm(
                _payload(email="ADA@example.ORG", link_account="on"), tournament=tournament
            )
            assert form.is_valid(), form.errors
            volunteer = form.save()
            assert User.objects.filter(email__iexact="ada@example.org").count() == 1
            assert volunteer.user == (existing or User.objects.get(email__iexact="ada@example.org"))


def facet_unlinking_revokes_the_staff_roles_the_form_showed(tournament):
    volunteer = PersonFactory(
        tournament=tournament, email="ada@example.org", staff_roles=["rescue.judge"]
    )
    account = volunteer.user

    form = VolunteerForm(_payload(assigned_roles=[]), tournament=tournament, instance=volunteer)
    assert form.is_valid(), form.errors
    saved = _save(form)

    saved.refresh_from_db()
    assert saved.user is None
    assert held_keys(tournament, account) == set()


def facet_an_email_or_id_differing_only_in_case_from_an_existing_volunteer_is_rejected(tournament):
    PersonFactory(tournament=tournament, email="Ada@Example.org", external_id="AB")
    form = VolunteerForm(_payload(email="ada@example.org", external_id="ab"), tournament=tournament)
    assert not form.is_valid()
    assert form.errors["email"]
    assert form.errors["external_id"]


def facet_editing_a_linked_volunteers_email_keeps_their_account_and_grants(tournament):
    volunteer = PersonFactory(
        tournament=tournament, email="ada@example.org", staff_roles=["rescue.judge"]
    )
    account = volunteer.user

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
    assert held_keys(tournament, account) == {"rescue.judge"}


def facet_one_account_cannot_back_two_volunteers_in_one_tournament(tournament):
    account = UserFactory(email="ada@example.org")
    PersonFactory(tournament=tournament, email="other@example.org", user=account)

    form = VolunteerForm(_payload(link_account="on"), tournament=tournament)
    assert not form.is_valid()
    assert "link_account" in form.errors


def facet_the_same_email_in_another_tournament_is_allowed_and_stored_lowercased(tournament):
    PersonFactory(tournament=TournamentFactory(), email="ada@example.org")
    form = VolunteerForm(_payload(email="Ada@Example.ORG"), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = form.save()
    volunteer.refresh_from_db()
    assert (volunteer.tournament, volunteer.email) == (tournament, "ada@example.org")


def facet_role_form_offers_the_tournament_leagues_and_allows_a_general_role(tournament, vocabulary):
    form = VolunteerRoleForm(tournament=tournament)
    assert list(form.fields["league"].queryset) == [vocabulary["rescue"], vocabulary["soccer"]]

    form = VolunteerRoleForm({"name": "Desk", "position": 0}, tournament=tournament)
    assert form.is_valid(), form.errors
    role = form.save()
    assert role.league is None
    assert role.tournament == tournament


def facet_role_form_rejects_a_name_that_clashes(tournament, vocabulary):
    for name in ["Maze Judge", "Referee"]:
        with facet((name,)):
            form = VolunteerRoleForm(
                {"league": vocabulary["rescue"].pk, "name": name, "position": 0},
                tournament=tournament,
            )
            assert not form.is_valid()


def facet_role_create_makes_one_role_per_ticked_league_or_a_general_one(tournament, vocabulary):
    for name, leagues, labels in [
        ("Judge", ["rescue", "soccer"], ["RES Judge", "SOC Judge"]),
        ("  Desk  ", [], ["Desk"]),
    ]:
        with facet(
            (
                name,
                leagues,
                labels,
            )
        ):
            form = VolunteerRoleCreateForm(
                {"name": name, "position": 0, "leagues": [vocabulary[key].pk for key in leagues]},
                tournament=tournament,
            )
            assert form.is_valid(), form.errors
            assert sorted(role.label for role in form.save()) == labels


def facet_role_create_rejects_bad_input(tournament, vocabulary):
    for name, leagues, field in [
        ("Maze Judge", ["rescue", "soccer"], "leagues"),
        ("Desk", [], "name"),
        ("Judge", ["foreign"], "leagues"),
        ("rescue judge", [], "name"),
    ]:
        with facet(
            (
                name,
                leagues,
                field,
            )
        ):
            RoleFactory(tournament=tournament, league=None, name="Desk")
            pks = {"rescue": vocabulary["rescue"].pk, "soccer": vocabulary["soccer"].pk}
            pks["foreign"] = LeagueFactory().pk

            form = VolunteerRoleCreateForm(
                {"name": name, "position": 0, "leagues": [pks[key] for key in leagues]},
                tournament=tournament,
            )

            assert not form.is_valid()
            assert field in form.errors


def facet_two_disciplines_save_and_warn(tournament):
    form = VolunteerForm(_payload(disciplines=["soccer", "rescue"]), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert volunteer.discipline_list == ["soccer", "rescue"]
    assert volunteer.league_type == "soccer"
    assert "more than one of Soccer, Rescue and OnStage" in form.discipline_warning()


def facet_one_discipline_has_no_warning_and_no_list(tournament):
    form = VolunteerForm(_payload(disciplines=["rescue"]), tournament=tournament)
    assert form.is_valid(), form.errors
    volunteer = _save(form)
    assert volunteer.disciplines == "" and volunteer.discipline_list == ["rescue"]
    assert form.discipline_warning() == ""


def facet_role_league_is_a_single_choice_pick_list_that_saves_the_league(tournament, vocabulary):
    league = vocabulary["rescue"]
    form = VolunteerRoleForm(
        {"league": league.pk, "name": "Desk", "position": 0}, tournament=tournament
    )
    assert form.is_valid(), form.errors
    assert form.save().league == league
    html = str(form["league"])
    assert "data-picklist" in html and 'type="radio"' in html
    assert re.search(rf'value="{league.pk}"[^>]*checked', html)


def test_the_volunteer_and_role_forms_validate_and_save(tournament, vocabulary):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_only_this_tournaments_custom_roles_are_offered_and_accepted,
        facet_an_email_less_referee_saves_unchanged,
        facet_stored_values_preselect_the_form,
        facet_preferences_are_free_text_and_assignments_are_saved,
        facet_league_type_can_be_left_unset_but_not_made_up,
        facet_a_staff_role_needs_a_login_account,
        facet_link_account_without_an_email_is_an_error,
        facet_link_account_reuses_or_creates_the_account_case_insensitively,
        facet_unlinking_revokes_the_staff_roles_the_form_showed,
        facet_an_email_or_id_differing_only_in_case_from_an_existing_volunteer_is_rejected,
        facet_editing_a_linked_volunteers_email_keeps_their_account_and_grants,
        facet_one_account_cannot_back_two_volunteers_in_one_tournament,
        facet_the_same_email_in_another_tournament_is_allowed_and_stored_lowercased,
        facet_role_form_offers_the_tournament_leagues_and_allows_a_general_role,
        facet_role_form_rejects_a_name_that_clashes,
        facet_role_create_makes_one_role_per_ticked_league_or_a_general_one,
        facet_role_create_rejects_bad_input,
        facet_two_disciplines_save_and_warn,
        facet_one_discipline_has_no_warning_and_no_list,
        facet_role_league_is_a_single_choice_pick_list_that_saves_the_league,
    )
