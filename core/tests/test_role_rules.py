"""Role rules: a role's minimum age and English level warn when a person falls short. A rule never
blocks; the warnings show beside an approval or an inline assign, and a committee member sets the
rules of their sport's roles (``core.people.role_edit``)."""

import pytest
from auditlog.models import LogEntry
from django.contrib import messages
from django.contrib.messages import get_messages

from core.models import RoleAssignment
from core.people.applications import record_application
from core.people.assign_warnings import gained_warnings
from core.people.league_limits import set_league_limit
from core.people.models import EnglishLevel, Person
from core.people.role_edit import editable_role_ids
from core.people.role_rules import warnings_for
from core.people.service import assign_role, assigned_tokens
from core.tests.factories import LeagueFactory, PersonFactory, RoleFactory, UserFactory
from core.tests.people_views_helpers import _url
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def chair(tournament):
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    return user


def _judge(tournament, **rules):
    return RoleFactory(tournament=tournament, name="IR Judge", **rules)


def test_a_role_without_rules_warns_nobody(tournament):
    person = PersonFactory(tournament=tournament, age=9, english_proficiency=EnglishLevel.NONE)
    assert warnings_for(person, _judge(tournament)) == []


def test_a_younger_person_gets_one_warning_naming_the_role_and_the_minimum(tournament):
    person = PersonFactory(tournament=tournament, age=14)
    [text] = warnings_for(person, _judge(tournament, min_age=16))
    assert "IR Judge" in text and "16" in text and "14" in text


@pytest.mark.parametrize("age", [16, 40])
def test_a_person_at_or_above_the_minimum_age_gets_no_warning(tournament, age):
    person = PersonFactory(tournament=tournament, age=age)
    assert warnings_for(person, _judge(tournament, min_age=16)) == []


def test_a_missing_age_with_a_rule_is_a_note(tournament):
    person = PersonFactory(tournament=tournament, age=None)
    [text] = warnings_for(person, _judge(tournament, min_age=16))
    assert "not given" in text


@pytest.mark.parametrize(
    ("have", "need", "warns"),
    [
        (EnglishLevel.BASIC, EnglishLevel.INTERMEDIATE, True),
        (EnglishLevel.NONE, EnglishLevel.BASIC, True),
        (EnglishLevel.INTERMEDIATE, EnglishLevel.INTERMEDIATE, False),
        (EnglishLevel.FLUENT, EnglishLevel.INTERMEDIATE, False),
        (EnglishLevel.NATIVE, EnglishLevel.FLUENT, False),
    ],
)
def test_english_is_checked_against_the_minimum_level(tournament, have, need, warns):
    person = PersonFactory(tournament=tournament, english_proficiency=have)
    assert bool(warnings_for(person, _judge(tournament, min_english=need))) is warns


def test_a_blank_english_level_with_a_rule_is_a_note(tournament):
    person = PersonFactory(tournament=tournament, english_proficiency="")
    [text] = warnings_for(person, _judge(tournament, min_english=EnglishLevel.BASIC))
    assert "not given" in text


def test_age_and_english_both_short_give_two_warnings_age_first(tournament):
    person = PersonFactory(tournament=tournament, age=14, english_proficiency=EnglishLevel.BASIC)
    role = _judge(tournament, min_age=16, min_english=EnglishLevel.FLUENT)
    age_text, english_text = warnings_for(person, role)
    assert "16" in age_text and "Fluent" in english_text


def test_approving_with_a_warning_still_approves_and_gives_the_role(host_client, host, tournament):
    role = _judge(tournament, min_age=16)
    person = PersonFactory(tournament=tournament, status=Person.Status.APPLIED, age=14)

    response = host_client.post(
        _url("application_decide", tournament, pk=person.pk),
        {"decision": "approve", "roles": [role.pk], "roles_shown": "1"},
    )

    assert response.status_code == 302
    person.refresh_from_db()
    assert (person.status, person.decided_by) == (Person.Status.APPROVED, host)
    assert RoleAssignment.objects.filter(person=person, role=role).exists()
    warnings = [
        str(message)
        for message in get_messages(response.wsgi_request)
        if message.level == messages.WARNING
    ]
    assert len(warnings) == 1 and "16" in warnings[0] and "14" in warnings[0]


def test_a_committee_member_sets_the_rules_of_their_sports_role(client, chair, tournament):
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    client.force_login(chair)

    response = client.post(
        _url("role_edit", tournament, pk=scorer.pk),
        {"description": "Keeps the score sheet.", "min_age": 16, "min_english": "basic"},
    )

    assert response.status_code == 302
    scorer.refresh_from_db()
    assert (scorer.description, scorer.min_age, scorer.min_english) == (
        "Keeps the score sheet.",
        16,
        EnglishLevel.BASIC,
    )
    change = (
        LogEntry.objects.get_for_object(scorer)
        .filter(action=LogEntry.Action.UPDATE)
        .latest("timestamp")
    )
    assert "min_age" in change.changes_dict


def test_a_committee_member_cannot_set_an_age_outside_10_to_120(client, chair, tournament):
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    client.force_login(chair)

    response = client.post(
        _url("role_edit", tournament, pk=scorer.pk),
        {"description": "", "min_age": 200, "min_english": ""},
    )

    assert response.status_code == 400
    assert "min_age" in response.context["form"].errors
    scorer.refresh_from_db()
    assert scorer.min_age is None


def test_a_committee_member_edits_only_their_sports_roles(tournament, chair):
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    field_lead = RoleFactory(tournament=tournament, sport="rescue", name="Field lead")

    ids = editable_role_ids(chair, tournament)

    assert scorer.pk in ids and field_lead.pk not in ids


def test_a_league_organizer_limited_to_some_leagues_cannot_edit_its_sports_roles(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user = UserFactory()
    set_league_limit(give_permission(user, tournament, "soccer.committee"), [league])
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")

    assert scorer.pk not in editable_role_ids(user, tournament)


def test_an_inline_assign_warns_only_for_a_role_newly_given(tournament, host):
    role = _judge(tournament, min_age=16)
    person = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=14)

    before = assigned_tokens([person])
    assign_role(person, role, by=host)
    [text] = gained_warnings(tournament, [person], before)
    assert "16" in text

    again = assigned_tokens([person])
    assert gained_warnings(tournament, [person], again) == []


def test_the_public_form_keeps_the_english_level_a_volunteer_chose(tournament):
    person = record_application(
        tournament,
        UserFactory(),
        first_name="Ada",
        last_name="Lovelace",
        details={"english_proficiency": EnglishLevel.FLUENT},
    )

    person.refresh_from_db()
    assert person.english_proficiency == EnglishLevel.FLUENT
