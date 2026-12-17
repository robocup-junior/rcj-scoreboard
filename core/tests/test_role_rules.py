"""Role requirements (#683): a role's minimum of a qualification warns when a person falls short.
A requirement never blocks; the warnings show beside an approval or an inline assign, and a
committee member sets the requirements of their sport's roles (``core.people.role_edit``)."""

import importlib
import re

import pytest
from auditlog.models import LogEntry
from django.contrib import messages
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.http import QueryDict
from django.urls import reverse

from core.forms.volunteer import VolunteerForm as PersonForm
from core.models import (
    JoinLink,
    PersonQualification,
    Qualification,
    RoleAssignment,
    RoleRequirement,
)
from core.people.applications import record_application
from core.people.assign_warnings import gained_warnings
from core.people.join_links import discipline_label, discipline_roles
from core.people.league_limits import set_league_limit
from core.people.models import EnglishLevel, Person
from core.people.qualifications import YES
from core.people.role_edit import editable_role_ids
from core.people.role_rules import warnings_for
from core.people.service import assign_role, assigned_tokens
from core.people.updates import shown_details
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.tests.people_views_helpers import _url
from core.tests.qualification_helpers import level_rows
from core.tests.volunteer_form_helpers import TICK
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

Kind = Qualification.Kind


@pytest.fixture
def chair(tournament):
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    return user


def _judge(tournament, **minimums):
    """The role "IR Judge" asking ``{qualification name: minimum}``."""
    role = RoleFactory(tournament=tournament, name="IR Judge")
    for name, minimum in minimums.items():
        RoleRequirement.objects.create(
            role=role, qualification=tournament.qualifications.get(name=name), minimum=minimum
        )
    return role


def _custom(tournament, name, kind, levels=()):
    return Qualification.objects.create(
        tournament=tournament, name=name, kind=kind, levels=list(levels)
    )


def _holds(person, qualification, value):
    PersonQualification.objects.create(person=person, qualification=qualification, value=value)


def _rows(tournament, **minimums):
    """The role form's Requirements rows asking ``{qualification name: minimum}``."""
    return {
        f"req-{q.pk}-minimum": minimums[q.name]
        for q in tournament.qualifications.filter(name__in=minimums)
    }


def _initial_inputs(response):
    """The hidden initial values a browser sends back, including those for unticked boxes."""
    return dict(
        re.findall(
            r'<input type="hidden" name="(initial-[^"]+)"(?: value="([^"]*)")?',
            response.content.decode(),
        )
    )


def test_a_role_without_requirements_warns_nobody(tournament):
    person = PersonFactory(tournament=tournament, age=9, english_proficiency=EnglishLevel.NONE)
    assert warnings_for(person, _judge(tournament)) == []


def test_a_yes_no_requirement_warns_only_those_without_it(tournament):
    first_aid = _custom(tournament, "First aid", Kind.YES_NO)
    role = _judge(tournament, **{"First aid": ""})
    has_it, lacks_it = PersonFactory.create_batch(2, tournament=tournament)
    _holds(has_it, first_aid, YES)

    assert warnings_for(has_it, role) == []
    [text] = warnings_for(lacks_it, role)
    assert "IR Judge" in text and "First aid" in text


@pytest.mark.parametrize(("value", "warns"), [("1", True), ("2", False), ("5", False)])
def test_a_number_requirement_warns_below_the_minimum(tournament, value, warns):
    seasons = _custom(tournament, "Seasons judged", Kind.NUMBER)
    person = PersonFactory(tournament=tournament)
    _holds(person, seasons, value)

    found = warnings_for(person, _judge(tournament, **{"Seasons judged": "2"}))

    assert bool(found) is warns
    if warns:
        assert "2 or more" in found[0] and "has 1" in found[0]


@pytest.mark.parametrize(("value", "warns"), [("Bronze", True), ("Silver", False), ("Gold", False)])
def test_a_levels_requirement_warns_below_the_minimum_level(tournament, value, warns):
    licence = _custom(tournament, "Licence", Kind.LEVELS, ["Bronze", "Silver", "Gold"])
    person = PersonFactory(tournament=tournament)
    _holds(person, licence, value)

    found = warnings_for(person, _judge(tournament, Licence="Silver"))

    assert bool(found) is warns
    if warns:
        assert "Silver or better" in found[0] and "Bronze" in found[0]


@pytest.mark.parametrize(("kind", "minimum"), [(Kind.NUMBER, "2"), (Kind.LEVELS, "Gold")])
def test_a_missing_value_with_a_requirement_is_a_note(tournament, kind, minimum):
    _custom(tournament, "Skill", kind, ["Silver", "Gold"] if kind == Kind.LEVELS else ())
    person = PersonFactory(tournament=tournament)

    [text] = warnings_for(person, _judge(tournament, Skill=minimum))

    assert "not given" in text


def test_the_builtin_age_reads_the_persons_age(tournament):
    role = _judge(tournament, Age="16")
    younger = PersonFactory(tournament=tournament, age=14)
    older = PersonFactory(tournament=tournament, age=16)
    unknown = PersonFactory(tournament=tournament, age=None)

    [text] = warnings_for(younger, role)
    assert "IR Judge" in text and "16" in text and "14" in text
    assert warnings_for(older, role) == []
    [note] = warnings_for(unknown, role)
    assert "not given" in note


@pytest.mark.parametrize(
    ("have", "need", "warns"),
    [
        (EnglishLevel.BASIC, EnglishLevel.INTERMEDIATE, True),
        (EnglishLevel.NONE, EnglishLevel.BASIC, True),
        ("", EnglishLevel.BASIC, True),
        (EnglishLevel.INTERMEDIATE, EnglishLevel.INTERMEDIATE, False),
        (EnglishLevel.NATIVE, EnglishLevel.FLUENT, False),
    ],
)
def test_the_builtin_english_reads_the_persons_english_level(tournament, have, need, warns):
    person = PersonFactory(tournament=tournament, english_proficiency=have)
    role = _judge(tournament, English=EnglishLevel(need).label)
    assert bool(warnings_for(person, role)) is warns


def test_several_short_requirements_warn_in_the_qualifications_order(tournament):
    person = PersonFactory(tournament=tournament, age=14, english_proficiency=EnglishLevel.BASIC)
    role = _judge(tournament, English=EnglishLevel.FLUENT.label, Age="16")
    age_text, english_text = warnings_for(person, role)
    assert "16" in age_text and "Fluent" in english_text


def test_approving_with_a_warning_still_approves_and_gives_the_role(host_client, host, tournament):
    role = _judge(tournament, Age="16")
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


def test_a_committee_member_sets_the_requirements_of_their_sports_role(client, chair, tournament):
    _custom(tournament, "First aid", Kind.YES_NO)
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    client.force_login(chair)

    response = client.post(
        _url("role_edit", tournament, pk=scorer.pk),
        {
            "description": "Keeps the score sheet.",
            **_rows(tournament, Age="16", English="Basic", **{"First aid": "on"}),
        },
    )

    assert response.status_code == 302
    scorer.refresh_from_db()
    assert scorer.description == "Keeps the score sheet."
    asked = dict(scorer.requirements.values_list("qualification__name", "minimum"))
    assert asked == {"Age": "16", "English": "Basic", "First aid": ""}
    requirement = scorer.requirements.get(qualification__name="Age")
    assert LogEntry.objects.get_for_object(requirement).filter(action=LogEntry.Action.CREATE)


@pytest.mark.parametrize("mode", ["international", "regular"])
def test_a_junior_exec_edits_a_description_only_in_international_mode(client, tournament, mode):
    tournament.approval_mode = mode
    tournament.save(update_fields=["approval_mode"])
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer", description="Old")
    user = UserFactory()
    PersonFactory(tournament=tournament, user=user, status=Person.Status.APPROVED)
    group = tournament.approval_groups.create(name="Junior execs", kind="junior_execs")
    group.members.create(user=user)
    client.force_login(user)

    response = client.post(
        _url("role_edit", tournament, pk=scorer.pk),
        {"description": "Keeps the score sheet.", **_rows(tournament, Age="16")},
    )

    scorer.refresh_from_db()
    if mode == "regular":
        assert response.status_code == 403
        assert scorer.description == "Old"
        return
    assert response.status_code == 302
    assert scorer.description == "Keeps the score sheet."
    assert not scorer.requirements.exists()  # a junior exec changes only the description
    assert LogEntry.objects.get_for_object(scorer).filter(action=LogEntry.Action.UPDATE)


def test_a_role_editor_can_clear_a_minimum_and_untick_a_requirement_after_an_error(
    client, chair, tournament
):
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    RoleRequirement.objects.create(
        role=scorer, qualification=tournament.qualifications.get(name="Age"), minimum="16"
    )
    first_aid = _custom(tournament, "First aid", Kind.YES_NO)
    RoleRequirement.objects.create(role=scorer, qualification=first_aid, minimum="")
    client.force_login(chair)
    url = _url("role_edit", tournament, pk=scorer.pk)

    rejected = client.post(
        url, {**_initial_inputs(client.get(url)), **_rows(tournament, Age="200")}
    )

    assert rejected.status_code == 400
    [age_row] = [row for row in rejected.context["requirements"] if row.errors]
    assert age_row.qualification.name == "Age"
    assert dict(scorer.requirements.values_list("qualification__name", "minimum")) == {
        "Age": "16",
        "First aid": "",
    }

    response = client.post(url, {**_initial_inputs(rejected), **_rows(tournament, Age="")})

    assert response.status_code == 302
    assert not scorer.requirements.exists()


def test_a_role_edit_keeps_requirements_added_or_changed_while_the_page_was_open(
    client, chair, tournament
):
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    age = RoleRequirement.objects.create(
        role=scorer, qualification=tournament.qualifications.get(name="Age"), minimum="16"
    )
    client.force_login(chair)
    url = _url("role_edit", tournament, pk=scorer.pk)
    rows = {**_initial_inputs(client.get(url)), **_rows(tournament, Age="16", English="Basic")}

    # Another organizer raises the minimum and requires a new qualification between the two rows.
    age.minimum = "18"
    age.save()
    briefing = _custom(tournament, "Briefing", Kind.YES_NO)
    RoleRequirement.objects.create(role=scorer, qualification=briefing, minimum="")

    response = client.post(url, {"description": "Keeps score.", **rows})

    assert response.status_code == 302
    scorer.refresh_from_db()
    assert scorer.description == "Keeps score."
    asked = dict(scorer.requirements.values_list("qualification__name", "minimum"))
    assert asked == {"Age": "18", "Briefing": "", "English": "Basic"}


def test_a_number_too_long_to_store_is_refused(client, chair, tournament):
    seasons = _custom(tournament, "Seasons judged", Kind.NUMBER)
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")
    huge = "9" * 61  # values and minimums are stored as text of at most 60 characters
    client.force_login(chair)

    response = client.post(
        _url("role_edit", tournament, pk=scorer.pk),
        {"description": "", **_rows(tournament, **{"Seasons judged": huge})},
    )
    form = PersonForm({f"qualification_{seasons.pk}": huge}, tournament=tournament)

    assert response.status_code == 400
    assert not scorer.requirements.exists()
    assert f"qualification_{seasons.pk}" in form.errors


def test_a_fellow_volunteer_who_approves_sees_no_warning(client, tournament):
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    applicant = make_applicant(tournament=tournament, leagues=[soccer], age=14)
    peer = UserFactory()
    inspector = give_permission(peer, tournament, "soccer.inspector").role
    RoleRequirement.objects.create(
        role=inspector, qualification=tournament.qualifications.get(name="Age"), minimum="16"
    )
    client.force_login(peer)

    response = client.post(
        _url("application_decide", tournament, pk=applicant.pk),
        {"decision": "approve", "roles": [inspector.pk], "roles_shown": "1"},
    )

    assert response.status_code == 302
    assert RoleAssignment.objects.filter(person=applicant, role=inspector).exists()
    levels = [message.level for message in get_messages(response.wsgi_request)]
    assert messages.WARNING not in levels


def test_a_new_role_in_several_leagues_asks_the_same_of_each(host_client, tournament):
    first, second = LeagueFactory.create_batch(2, tournament=tournament, league_type="soccer")

    response = host_client.post(
        _url("role_create", tournament),
        {
            "name": "Scorer",
            "leagues": [first.pk, second.pk],
            "position": 0,
            **_rows(tournament, Age="16"),
        },
    )

    assert response.status_code == 302
    asked = RoleRequirement.objects.filter(role__name="Scorer")
    assert sorted(asked.values_list("role__league", "minimum")) == [
        (first.pk, "16"),
        (second.pk, "16"),
    ]


def test_a_league_organizer_limited_to_some_leagues_cannot_edit_its_sports_roles(tournament, chair):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user = UserFactory()
    set_league_limit(give_permission(user, tournament, "soccer.committee"), [league], limited=True)
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer")

    assert scorer.pk not in editable_role_ids(user, tournament)
    assert scorer.pk in editable_role_ids(chair, tournament)


def test_an_inline_assign_warns_only_for_a_role_newly_given(tournament, host):
    role = _judge(tournament, Age="16")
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


def test_an_approved_application_keeps_a_blank_number_but_an_unticked_yes_no_is_a_no(tournament):
    first_aid = _custom(tournament, "First aid", Kind.YES_NO)
    seasons = _custom(tournament, "Seasons judged", Kind.NUMBER)
    user = UserFactory()

    names = {"first_name": "Ada", "last_name": "Lovelace"}

    person = record_application(
        tournament, user, **names, qualifications={first_aid: YES, seasons: "3"}
    )
    assert dict(person.qualification_values.values_list("qualification__name", "value")) == {
        "First aid": YES,
        "Seasons judged": "3",
    }

    person.status = Person.Status.APPROVED
    person.save(update_fields=["status"])
    record_application(tournament, user, **names, qualifications={first_aid: "", seasons: ""})
    assert dict(person.qualification_values.values_list("qualification__name", "value")) == {
        "Seasons judged": "3"
    }


def test_a_volunteer_can_untick_one_qualification_without_reversing_an_organizers_edits(
    client, public_tournament
):
    cache.clear()
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    first_aid = _custom(public_tournament, "First aid", Kind.YES_NO)
    briefing = _custom(public_tournament, "Briefing", Kind.YES_NO)
    licence = _custom(public_tournament, "Licence", Kind.YES_NO)
    user = UserFactory()
    person = PersonFactory(tournament=public_tournament, user=user, status=Person.Status.APPROVED)
    _holds(person, briefing, YES)
    _holds(person, licence, YES)
    client.force_login(user)
    url = _url("volunteer_form", public_tournament)
    page = client.get(url)

    # The organizer grants First aid and revokes Licence. The volunteer unticks only Briefing.
    _holds(person, first_aid, YES)
    person.qualification_values.get(qualification=licence).delete()
    response = client.post(
        url,
        {
            **_initial_inputs(page),
            "first_name": "Ava",
            "last_name": "Helper",
            f"wish_roles_{runner.pk}": "1",
            f"qualification_{licence.pk}": "on",
            **TICK,
        },
    )

    assert response.status_code == 302
    assert dict(person.qualification_values.values_list("qualification__name", "value")) == {
        "First aid": YES
    }


def test_the_person_form_has_one_field_per_custom_qualification_and_saves_them(tournament):
    first_aid = _custom(tournament, "First aid", Kind.YES_NO)
    licence = _custom(tournament, "Licence", Kind.LEVELS, levels=["Bronze", "Gold"])
    person = PersonFactory(tournament=tournament)
    _holds(person, first_aid, YES)
    base = {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.org"}
    base |= {"gender": "female", "age": "31", "country": "GB", "english_proficiency": "native"}

    form = PersonForm(
        {**base, f"qualification_{licence.pk}": "Gold"}, tournament=tournament, instance=person
    )
    assert form.qualification_names == [
        f"qualification_{first_aid.pk}",
        f"qualification_{licence.pk}",
    ]
    assert form.is_valid(), form.errors
    form.sync_related(form.save(), granted_by=UserFactory())
    # The unticked box drops First aid; Age and English stay the person's own fields.
    assert dict(person.qualification_values.values_list("qualification__name", "value")) == {
        "Licence": "Gold"
    }


@pytest.fixture
def licence(tournament):
    """Licence: Bronze < Silver < Gold; one person holds Bronze, one Silver; IR Judge asks Bronze."""
    licence = _custom(tournament, "Licence", Kind.LEVELS, ["Bronze", "Silver", "Gold"])
    bronze, silver = PersonFactory.create_batch(2, tournament=tournament)
    _holds(bronze, licence, "Bronze")
    _holds(silver, licence, "Silver")
    _judge(tournament, Licence="Bronze")
    return licence


def test_renaming_a_level_keeps_the_values_and_minimums_that_named_it(host_client, licence):
    url = _url("qualification_edit", licence.tournament, pk=licence.pk)
    rows = [("Bronze", "Silver", 1), ("Silver", "Bronze", 2), ("Gold", "Gold", 3)]

    response = host_client.post(
        url, {"name": "Licence", "position": 0, **level_rows(*rows, ("", "Platinum", ""))}
    )

    assert response.status_code == 302
    licence.refresh_from_db()
    assert licence.levels == ["Silver", "Bronze", "Gold", "Platinum"]
    # The two names swapped: each person keeps their level under its new name.
    assert sorted(licence.person_values.values_list("value", flat=True)) == ["Bronze", "Silver"]
    assert list(licence.requirements.values_list("minimum", flat=True)) == ["Silver"]


def test_removing_a_held_level_asks_first_then_clears_what_named_it(host_client, licence):
    url = _url("qualification_edit", licence.tournament, pk=licence.pk)
    rows = level_rows(("-Bronze", "Bronze", 1), ("Silver", "Silver", 3), ("Gold", "Gold", 2))
    data = {"name": "Licence", "position": 0, **rows}

    asked = host_client.post(url, data)

    assert asked.status_code == 200
    assert (
        "held by 1 person(s) and asked for by 1 role(s)"
        in asked.context["replace_confirm"]["replaces"]
    )
    licence.refresh_from_db()
    assert licence.levels == ["Bronze", "Silver", "Gold"]
    assert licence.person_values.count() == 2 and licence.requirements.exists()

    response = host_client.post(url, {**data, "confirm_replace": "1"})

    assert response.status_code == 302
    licence.refresh_from_db()
    assert licence.levels == ["Gold", "Silver"]
    assert list(licence.person_values.values_list("value", flat=True)) == ["Silver"]
    assert not licence.requirements.exists()


def test_an_archived_tournaments_role_form_is_read_only(host_client, tournament):
    _custom(tournament, "First aid", Kind.YES_NO)
    role = _judge(tournament, Age="16")
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])

    response = host_client.get(_url("role_edit", tournament, pk=role.pk))

    assert response.status_code == 200
    assert response.context["read_only"]
    assert all(row["minimum"].field.disabled for row in response.context["requirements"])
    assert all(field.field.disabled for field in response.context["form"])
    assert re.search(rb'<input[^>]*name="req-\d+-minimum"[^>]*disabled', response.content)


def test_the_migration_seeds_age_and_english_once_per_tournament():
    tournament = TournamentFactory()
    tournament.qualifications.all().delete()
    seed = importlib.import_module("core.migrations.0005_role_rules").seed_builtin_qualifications
    apps = MigrationExecutor(connection).loader.project_state().apps

    seed(apps, None)
    seed(apps, None)

    seeded = tournament.qualifications.values_list("person_field", "name", "kind", "levels")
    assert list(seeded) == [
        (Qualification.PersonField.AGE, "Age", Kind.NUMBER, []),
        (Qualification.PersonField.ENGLISH, "English", Kind.LEVELS, list(EnglishLevel.labels)),
    ]
    [entry] = LogEntry.objects.filter(
        object_pk=str(tournament.pk), additional_data__migration="core.0005_role_rules"
    )
    assert entry.changes_dict == {"Qualifications": ["", "Age, English"]}


def _person_page_post(tournament, person, seasons, token):
    """What the person page built for ``person`` posts back unchanged, with ``token``."""
    data = QueryDict(mutable=True)
    data.update(
        {
            "first_name": person.first_name,
            "last_name": person.last_name,
            "email": person.email,
            "gender": person.gender,
            "age": str(person.age),
            "country": "GB",
            "english_proficiency": person.english_proficiency,
            f"qualification_{seasons.pk}": "1",
            "shown_details": token,
        }
    )
    return PersonForm(data, tournament=tournament, instance=Person.objects.get(pk=person.pk))


def test_a_re_sent_english_level_or_value_refuses_a_person_page_opened_before(tournament):
    seasons = _custom(tournament, "Seasons judged", Kind.NUMBER)
    user = UserFactory()
    sent = {"first_name": "Ada", "last_name": "Lovelace"}
    person = record_application(
        tournament,
        user,
        **sent,
        details={"gender": "female", "age": 30, "english_proficiency": "basic"},
        qualifications={seasons: "1"},
    )
    person.status = Person.Status.APPROVED
    person.save(update_fields=["status"])
    page = Person.objects.get(pk=person.pk)
    token = shown_details(page)

    record_application(
        tournament,
        user,
        **sent,
        details={"english_proficiency": "fluent"},
        qualifications={seasons: "5"},
    )

    stale = _person_page_post(tournament, page, seasons, token)
    assert not stale.is_valid() and stale.stale_details
    # A page opened after the re-send carries the new token and saves.
    now = Person.objects.get(pk=person.pk)
    fresh = _person_page_post(tournament, now, seasons, shown_details(now))
    assert fresh.is_valid(), fresh.errors
    fresh.sync_related(fresh.save(), granted_by=UserFactory())
    assert person.qualification_values.get().value == "1"


@pytest.mark.parametrize("page", ["join_link", "tournament_page"])
@pytest.mark.parametrize("found_by", ["account", "email"])
def test_an_approved_persons_yes_no_value_is_shown_ticked_and_kept(client, page, found_by):
    cache.clear()
    tournament = TournamentFactory(is_public=True)
    LeagueFactory(tournament=tournament, league_type="rescue")
    runner = RoleFactory(tournament=tournament, name="Runner")
    first_aid = _custom(tournament, "First aid", Kind.YES_NO)
    user = UserFactory(first_name="Ava", last_name="Helper")
    person = PersonFactory(
        tournament=tournament,
        user=user if found_by == "account" else None,
        email=user.email,
        status=Person.Status.APPROVED,
    )
    _holds(person, first_aid, YES)  # set by an organizer
    if page == "join_link":
        host = TournamentMembershipFactory(tournament=tournament).user
        link = JoinLink.create_for(
            tournament,
            created_by=host,
            label=discipline_label("rescue"),
            roles=discipline_roles(tournament, "rescue"),
            auto_approve=False,
        )
        url, extra = reverse("core:join_code", args=[link.code]), {}
    else:
        url = reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})
        extra = {f"wish_roles_{runner.pk}": "1"}
    client.force_login(user)
    name = f"qualification_{first_aid.pk}"

    shown = client.get(url)
    assert shown.context["form"].initial[name] is True
    assert re.search(rf'<input[^>]*name="{name}"[^>]*checked'.encode(), shown.content)

    data = {
        **_initial_inputs(shown),
        "first_name": "Ava",
        "last_name": "Helper",
        name: "on",
        **TICK,
    }
    sent = client.post(url, {**data, **extra})
    assert sent.status_code == 302
    person.refresh_from_db()
    assert person.status == Person.Status.APPROVED
    assert person.qualification_values.get().value == YES
