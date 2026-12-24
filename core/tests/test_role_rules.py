"""Role requirements (#683): a role's minimum of a qualification warns when a person falls short.
A requirement never blocks; the warnings show beside an approval, an inline assign or a saved
person, and a committee member sets the requirements of their sport's roles
(``core.people.role_edit``)."""

import datetime
import importlib
import re
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib import messages
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.test.utils import CaptureQueriesContext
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
from core.people.models import EnglishLevel, Person
from core.people.qualifications import YES
from core.people.role_rules import warnings_for
from core.people.role_shortfalls import RoleShortfalls
from core.people.role_tokens import assigned_tokens
from core.people.service import assign_role
from core.scopes import staff_snapshot
from core.templatetags.role_marks import role_mark_of_referee
from core.tests.factories import (
    FieldFactory,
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
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.facets import run_facets
from tests.helpers import decide_data, give_permission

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


def facet_a_role_without_requirements_warns_nobody(tournament):
    person = PersonFactory(tournament=tournament, age=9, english_proficiency=EnglishLevel.NONE)
    assert warnings_for(person, _judge(tournament)) == []


def facet_a_yes_no_requirement_warns_only_those_without_it(tournament):
    first_aid = _custom(tournament, "First aid", Kind.YES_NO)
    role = _judge(tournament, **{"First aid": ""})
    has_it, lacks_it = PersonFactory.create_batch(2, tournament=tournament)
    _holds(has_it, first_aid, YES)

    assert warnings_for(has_it, role) == []
    [text] = warnings_for(lacks_it, role)
    assert "IR Judge" in text and "First aid" in text


def facet_a_number_requirement_warns_below_the_minimum(tournament):
    seasons = _custom(tournament, "Seasons judged", Kind.NUMBER)
    role = _judge(tournament, **{"Seasons judged": "2"})
    for value, warns in (("1", True), ("2", False)):
        person = PersonFactory(tournament=tournament)
        _holds(person, seasons, value)

        found = warnings_for(person, role)

        assert bool(found) is warns, value
        if warns:
            assert "2 or more" in found[0] and "has 1" in found[0]


def facet_a_levels_requirement_warns_below_the_minimum_level(tournament):
    licence = _custom(tournament, "Licence", Kind.LEVELS, ["Bronze", "Silver", "Gold"])
    role = _judge(tournament, Licence="Silver")
    for value, warns in (("Bronze", True), ("Silver", False)):
        person = PersonFactory(tournament=tournament)
        _holds(person, licence, value)

        found = warnings_for(person, role)

        assert bool(found) is warns, value
        if warns:
            assert "Silver or better" in found[0] and "Bronze" in found[0]


def facet_a_missing_value_with_a_requirement_is_a_note(tournament):
    _custom(tournament, "Skill", Kind.NUMBER)
    person = PersonFactory(tournament=tournament)

    [text] = warnings_for(person, _judge(tournament, Skill="2"))

    assert "not given" in text


def facet_the_builtin_age_reads_the_persons_age(tournament):
    role = _judge(tournament, Age="16")
    younger = PersonFactory(tournament=tournament, age=14)
    older = PersonFactory(tournament=tournament, age=16)
    unknown = PersonFactory(tournament=tournament, age=None)

    [text] = warnings_for(younger, role)
    assert "IR Judge" in text and "16" in text and "14" in text
    assert warnings_for(older, role) == []
    [note] = warnings_for(unknown, role)
    assert "not given" in note


def facet_the_builtin_english_reads_the_persons_english_level(tournament):
    role = _judge(tournament, English=EnglishLevel.INTERMEDIATE.label)
    for have, warns in (
        (EnglishLevel.BASIC, True),
        ("", True),
        (EnglishLevel.INTERMEDIATE, False),
        (EnglishLevel.NATIVE, False),
    ):
        person = PersonFactory(tournament=tournament, english_proficiency=have)
        assert bool(warnings_for(person, role)) is warns, have


def facet_several_short_requirements_warn_in_the_qualifications_order(tournament):
    person = PersonFactory(tournament=tournament, age=14, english_proficiency=EnglishLevel.BASIC)
    role = _judge(tournament, English=EnglishLevel.FLUENT.label, Age="16")
    age_text, english_text = warnings_for(person, role)
    assert "16" in age_text and "Fluent" in english_text


def facet_approving_with_a_warning_still_approves_and_gives_the_role(host_client, host, tournament):
    role = _judge(tournament, Age="16")
    person = PersonFactory(tournament=tournament, status=Person.Status.APPLIED, age=14)

    response = host_client.post(
        _url("application_decide", tournament, pk=person.pk),
        decide_data(person, "approve", roles=[role.pk], roles_shown="1"),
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


def facet_a_committee_member_sets_the_requirements_of_their_sports_role(client, chair, tournament):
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


def facet_a_junior_exec_edits_a_description_only_in_international_mode(client, tournament):
    scorer = RoleFactory(tournament=tournament, sport="soccer", name="Scorer", description="Old")
    user = UserFactory()
    PersonFactory(tournament=tournament, user=user, status=Person.Status.APPROVED)
    group = tournament.approval_groups.create(name="Junior execs", kind="junior_execs")
    group.members.create(user=user)
    client.force_login(user)
    url = _url("role_edit", tournament, pk=scorer.pk)
    data = {"description": "Keeps the score sheet.", **_rows(tournament, Age="16")}

    tournament.approval_mode = "regular"
    tournament.save(update_fields=["approval_mode"])
    assert client.post(url, data).status_code == 403
    scorer.refresh_from_db()
    assert scorer.description == "Old"

    tournament.approval_mode = "international"
    tournament.save(update_fields=["approval_mode"])
    assert client.post(url, data).status_code == 302
    scorer.refresh_from_db()
    assert scorer.description == "Keeps the score sheet."
    assert not scorer.requirements.exists()  # a junior exec changes only the description
    assert LogEntry.objects.get_for_object(scorer).filter(action=LogEntry.Action.UPDATE)


def facet_a_role_editor_can_clear_a_minimum_and_untick_a_requirement_after_an_error(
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


def facet_a_role_edit_keeps_requirements_added_or_changed_while_the_page_was_open(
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


def facet_a_number_too_long_to_store_is_refused(client, chair, tournament):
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


def facet_a_fellow_volunteer_who_approves_sees_no_warning(client, tournament):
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
        decide_data(applicant, "approve", roles=[inspector.pk], roles_shown="1"),
    )

    assert response.status_code == 302
    assert RoleAssignment.objects.filter(person=applicant, role=inspector).exists()
    levels = [message.level for message in get_messages(response.wsgi_request)]
    assert messages.WARNING not in levels


def facet_a_new_role_in_several_leagues_asks_the_same_of_each(host_client, tournament):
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


def facet_an_inline_assign_warns_only_for_a_role_newly_given(tournament, host):
    role = _judge(tournament, Age="16")
    person = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=14)

    before = assigned_tokens([person])
    assign_role(person, role, by=host)
    [text] = gained_warnings(tournament, [person], before)
    assert "16" in text

    again = assigned_tokens([person])
    assert gained_warnings(tournament, [person], again) == []


def facet_an_approved_application_keeps_a_blank_number_but_an_unticked_yes_no_is_a_no(tournament):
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


def facet_the_person_form_has_one_field_per_custom_qualification_and_saves_them(tournament):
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


def facet_renaming_a_level_keeps_the_values_and_minimums_that_named_it(host_client, licence):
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


def facet_removing_a_held_level_asks_first_then_clears_what_named_it(host_client, licence):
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


def facet_an_archived_tournaments_role_form_is_read_only(host_client, tournament):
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


@pytest.mark.sweep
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


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("page", "found_by"),
    [
        pytest.param("join_link", "account", marks=pytest.mark.sweep),
        ("tournament_page", "email"),
    ],
)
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


def _saving_a_person_warns(host_client, tournament, page):
    """The age just typed counts, not the stored one; a second save gives nothing new."""
    role = _judge(tournament, Age="16")
    kwargs = {}
    if page == "person_edit":
        stored = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=20)
        kwargs = {"pk": stored.pk}
    data = {"first_name": "Ada", "last_name": "Lovelace", "age": "14", "assigned_roles": [role.pk]}

    response = host_client.post(_url(page, tournament, **kwargs), data)
    assert response.status_code == 302, response.context["form"].errors
    person = tournament.people.get(first_name="Ada")
    assert person.assignments.filter(role=role).exists()
    [warning] = [str(m) for m in get_messages(response.wsgi_request) if m.level == messages.WARNING]
    assert warning.startswith("Ada Lovelace: IR Judge asks for Age 16 or more")

    host_client.get(response.url)  # shows the message, so it is gone
    again = host_client.post(_url("person_edit", tournament, pk=person.pk), data)
    assert again.status_code == 302
    assert not [m for m in get_messages(again.wsgi_request) if m.level == messages.WARNING]


def facet_creating_a_person_warns_about_the_roles_it_gives(host_client, tournament):
    _saving_a_person_warns(host_client, tournament, "person_create")


def facet_editing_a_person_warns_about_the_roles_it_newly_gives(host_client, tournament):
    _saving_a_person_warns(host_client, tournament, "person_edit")


def _young_judge(tournament, host):
    person = PersonFactory(tournament=tournament, status=Person.Status.APPROVED, age=14)
    assign_role(person, _judge(tournament, Age="16"), by=host)
    return person


def _refereed_match(tournament, person):
    match = MatchFactory(
        stage__league__tournament=tournament,
        field=FieldFactory(tournament=tournament),
        scheduled_start=datetime.datetime.combine(
            tournament.start_date,
            datetime.time(10),
            tzinfo=zoneinfo.ZoneInfo(tournament.timezone),
        ),
    )
    referee = RefereeFactory(tournament=tournament, person=person)
    MatchRefereeFactory(match=match, referee=referee)


def facet_a_persons_page_warns_about_the_roles_they_hold_until_they_meet_them(
    host_client, host, tournament
):
    person = _young_judge(tournament, host)
    url = _url("person_edit", tournament, pk=person.pk)
    assert b"data-role-warnings" in host_client.get(url).content

    person.age = None  # not given: here, and no mark
    person.save(update_fields=["age"])
    shown = host_client.get(url).content
    assert b"Age is not given" in shown
    assert b"data-role-mark=" not in shown

    person.age = 16
    person.save(update_fields=["age"])
    assert b"data-role-warnings" not in host_client.get(url).content


def facet_only_those_who_decide_on_the_role_see_a_shortfall(host, tournament, chair):
    person = _young_judge(tournament, host)

    def seen_by(user):
        return person.pk in RoleShortfalls(tournament, staff_snapshot(user, tournament)).by_person

    assert seen_by(host)
    assert not seen_by(chair)  # the soccer committee, while the role is of no sport
    role = person.assignments.get().role
    role.sport = "soccer"
    role.save(update_fields=["sport"])
    assert seen_by(chair)


def facet_the_mark_is_after_the_name_on_lists_and_not_on_the_public_schedule(
    host_client, host, tournament
):
    person = _young_judge(tournament, host)
    _refereed_match(tournament, person)
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    people = _url("people", tournament)
    schedule = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    mark = b'data-role-mark="IR Judge asks for Age 16 or more; this person has 14."'

    assert mark in host_client.get(people).content
    assert mark in host_client.get(schedule).content

    public = Client().get(schedule).content
    assert person.full_name.encode() in public
    assert mark not in public


def facet_the_calendar_marks_a_referee_who_falls_short(host_client, host, tournament):
    person = _young_judge(tournament, host)
    _refereed_match(tournament, person)

    data = host_client.get(_url("calendar_data", tournament)).json()

    rows = [row for item in data["matches"] for row in item["people"]]
    [marked] = [row for row in rows if "marks" in row]
    [(index, text)] = marked["marks"].items()
    assert marked["names"][int(index)] == person.full_name
    assert "this person has 14" in text


def facet_a_mark_is_found_by_account_by_referee_id_and_on_the_referee_calendar(
    host_client, host, tournament, chair, rf
):
    person = _young_judge(tournament, host)
    person.user = UserFactory()
    person.save(update_fields=["user"])
    _refereed_match(tournament, person)
    referee = person.referee
    text = "IR Judge asks for Age 16 or more; this person has 14."

    shortfalls = RoleShortfalls(tournament, staff_snapshot(host, tournament))
    assert shortfalls.of(person.user) == shortfalls.of(referee) == text
    assert shortfalls.of(chair) == ""

    request = rf.get("/")
    request.user = host
    context = {"request": request, "tournament": tournament}
    assert text in role_mark_of_referee(context, referee.pk)  # the referee plan's

    data = host_client.get(_url("calendar_data", tournament), {"by": "people"}).json()
    [column] = [table for table in data["tables"] if table["id"] == f"referee:{referee.pk}"]
    assert column["mark"] == text


def facet_the_people_calendar_reads_the_shortfalls_once(host_client, host, tournament):
    _refereed_match(tournament, _young_judge(tournament, host))
    with CaptureQueriesContext(connection) as queries:
        host_client.get(_url("calendar_data", tournament), {"by": "people"})
    reads = [q for q in queries if 'FROM "core_rolerequirement"' in q["sql"]]
    assert len(reads) == 1


def test_who_sees_that_a_person_falls_short_of_a_role(host_client, host, tournament, chair, rf):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_persons_page_warns_about_the_roles_they_hold_until_they_meet_them,
        facet_only_those_who_decide_on_the_role_see_a_shortfall,
        facet_the_mark_is_after_the_name_on_lists_and_not_on_the_public_schedule,
        facet_the_calendar_marks_a_referee_who_falls_short,
        facet_a_mark_is_found_by_account_by_referee_id_and_on_the_referee_calendar,
        facet_the_people_calendar_reads_the_shortfalls_once,
    )


def test_what_a_roles_requirements_warn_and_how_a_person_meets_them(tournament, host):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_role_without_requirements_warns_nobody,
        facet_a_yes_no_requirement_warns_only_those_without_it,
        facet_a_number_requirement_warns_below_the_minimum,
        facet_a_levels_requirement_warns_below_the_minimum_level,
        facet_a_missing_value_with_a_requirement_is_a_note,
        facet_the_builtin_age_reads_the_persons_age,
        facet_the_builtin_english_reads_the_persons_english_level,
        facet_several_short_requirements_warn_in_the_qualifications_order,
        facet_an_inline_assign_warns_only_for_a_role_newly_given,
        facet_an_approved_application_keeps_a_blank_number_but_an_unticked_yes_no_is_a_no,
        facet_the_person_form_has_one_field_per_custom_qualification_and_saves_them,
    )


def test_a_role_form_sets_what_a_role_asks_and_approving_warns(
    host_client, host, tournament, client, chair
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_approving_with_a_warning_still_approves_and_gives_the_role,
        facet_a_committee_member_sets_the_requirements_of_their_sports_role,
        facet_a_junior_exec_edits_a_description_only_in_international_mode,
        facet_a_role_editor_can_clear_a_minimum_and_untick_a_requirement_after_an_error,
        facet_a_role_edit_keeps_requirements_added_or_changed_while_the_page_was_open,
        facet_a_number_too_long_to_store_is_refused,
        facet_a_fellow_volunteer_who_approves_sees_no_warning,
        facet_creating_a_person_warns_about_the_roles_it_gives,
        facet_editing_a_person_warns_about_the_roles_it_newly_gives,
        facet_a_new_role_in_several_leagues_asks_the_same_of_each,
        facet_an_archived_tournaments_role_form_is_read_only,
    )


def test_a_levels_qualification_renames_and_removes_levels_with_what_names_them(
    host_client, licence, client, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_renaming_a_level_keeps_the_values_and_minimums_that_named_it,
        facet_removing_a_held_level_asks_first_then_clears_what_named_it,
    )
