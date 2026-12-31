"""What the two answers do (#692): archiving blanks the volunteers who did not tick "Retain my
data", and a new application starts from the answers given at the last tournament."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink
from core.people import retention
from core.people.approval_models import (
    ApplicationDecision,
    ApplicationDraft,
    UnconfirmedApplication,
)
from core.people.consent import record_answers
from core.people.models import Person
from core.people.onsite_models import NoShow
from core.people.qualifications import PersonQualification, Qualification
from core.people.service import referee_role
from core.tests.factories import (
    PersonFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
    past_entry,
)
from core.tests.volunteer_form_helpers import TICK, volunteer_url
from core.tests.volunteer_form_helpers import volunteer as volunteer
from soccer.models import MatchReferee
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, eligible_referee

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

DETAILS = {
    "external_id": "ext-7",
    "gender": "female",
    "age": 31,
    "country": "AT",
    "region": "austria",
    "english_proficiency": "fluent",
    "notes": "Arrives Friday",
    "preferences": "Maze judge",
    "languages": "German",
    "tshirt_size": "m",
    "application_note": "I judged in 2023",
    "motivation": "My daughter competes",
    "about": "I teach in Graz",
    "accommodation_support": True,
    "retraction_reason": "Exams",
    "preferred_roles": [{"rank": 1, "role_name": "Referee", "league": None}],
    "referee_answers": {"organizations": ["RCJ"]},
    "referee_answers_decided": {"organizations": ["RCJ"]},
    "application_decided": {"note": "I judged in 2023"},
    "dietary": ["vegan"],
    "past_tournaments": [past_entry()],
    "dietary_note": "No nuts",
    "other_limitations": "Hard of hearing",
    "symposium_attending": True,
    "availability_note": "Leaving at noon on Friday",
    "travelling_with_team": True,
    "team_name": "RoboOtters",
    "staying_with_team": True,
    "arrival_at": datetime.datetime(2027, 4, 8, 12, tzinfo=datetime.UTC),
    "departure_unknown": True,
    "visa_letter": True,
}


def _volunteer_with_everything(tournament, stage):
    """A referee of a match with every detail the archive may blank (available all morning)."""
    referee = eligible_referee(
        stage.league,
        person__email="ada@example.test",
        person__first_name="Ada",
        person__last_name="Lovelace",
        **{f"person__{name}": value for name, value in DETAILS.items()},
    )
    person = referee.person
    first_aid = Qualification.objects.create(tournament=tournament, name="First aid", kind="yes_no")
    PersonQualification.objects.create(person=person, qualification=first_aid, value="yes")
    match = MatchFactory(stage=stage, scheduled_start=at(tournament, 9))
    MatchReferee.objects.create(match=match, referee=referee)
    _decide(person)
    return person


def _decide(person):
    """An approval whose warning quotes the age."""
    return ApplicationDecision.objects.create(
        person=person,
        action=ApplicationDecision.Action.APPROVE,
        warnings=["Referee asks for age 16 or more; this person has 15."],
        note="Can your mother drive you?",
    )


def _archive_url(tournament):
    return reverse("tournament:archive", kwargs={"slug": tournament.slug})


def _draft(tournament):
    """An application nobody sent, "Retain my data" ticked."""
    return ApplicationDraft.objects.create(
        tournament=tournament, user=UserFactory(), data={"retain_data": "on"}
    )


def _assert_details_blanked(person):
    person.refresh_from_db()
    assert person.email == ""
    assert {name: getattr(person, name) for name in DETAILS} == {
        **dict.fromkeys(DETAILS, ""),
        "age": None,
        "preferred_roles": [],
        "referee_answers": {},
        "referee_answers_decided": {},
        "application_decided": {},
        "dietary": [],
        "past_tournaments": [],
        "other_limitations": "",
        "symposium_attending": False,
        "travelling_with_team": False,
        "staying_with_team": None,
        "arrival_at": None,
        "departure_unknown": False,
        "visa_letter": False,
        "accommodation_support": False,
    }


def _assert_blanked(person):
    _assert_details_blanked(person)
    assert not person.availability.exists()
    assert not person.qualification_values.exists()
    decision = person.application_decisions.get()  # the decision stays, what it quoted goes
    assert (decision.warnings, decision.note) == ([], "")
    # The tournament's records stay: the name, and the referee on their match.
    assert (person.first_name, person.last_name) == ("Ada", "Lovelace")
    assert person.referee.match_assignments.exists()


@pytest.mark.usefixtures("archive_deletes_data")
def test_archiving_blanks_who_did_not_tick_retain_and_keeps_who_did(
    host_client, host, tournament, stage
):
    plain = _volunteer_with_everything(tournament, stage)
    plain.email, plain.tshirt_size = "ada@lovelace.test", "xl"
    plain.preferred_roles = [{"rank": 1, "role_name": "Maze judge 7", "league": None}]
    plain.save()
    kept_details = {**DETAILS, "external_id": "ext-8"}
    kept = PersonFactory(tournament=tournament, retain_data_at=timezone.now(), **kept_details)
    kept_warnings = _decide(kept).warnings
    for person in (plain, kept):
        NoShow.objects.create(person=person, reason="Ill", told_us=True)
    choice = Person.objects.create(
        tournament=tournament, first_name="Cy", last_name="C", dietary=["vegan"]
    )
    other = PersonFactory(dietary=["kosher"])
    _draft(tournament)
    elsewhere = _draft(TournamentFactory())
    for place, token_hash in ((tournament, "a"), (elsewhere.tournament, "b")):
        UnconfirmedApplication.objects.create(
            tournament=place, email="ada@lovelace.test", token_hash=token_hash, data={}
        )
    url = _archive_url(tournament)
    page = host_client.get(url)
    assert (page.context["blank_count"], page.context["draft_count"]) == (2, 1)

    archived = host_client.post(url, {"archive": "1"})
    (said,) = get_messages(archived.wsgi_request)
    assert "Deleted 1 unsent application draft." in str(said)  # and not a word of the other kind
    assert list(ApplicationDraft.objects.all()) == [elsewhere]
    assert UnconfirmedApplication.objects.get().tournament == elsewhere.tournament
    _assert_blanked(plain)
    entry = LogEntry.objects.filter(object_pk=plain.pk, content_type__model="person").latest("pk")
    assert entry.actor == host
    kept.refresh_from_db()
    assert {name: getattr(kept, name) for name in DETAILS} == kept_details
    assert kept.application_decisions.get().warnings == kept_warnings
    plain.no_show.refresh_from_db()
    assert (plain.no_show.reason, plain.no_show.told_us) == ("", True)
    assert kept.no_show.reason == "Ill"
    choice.refresh_from_db()
    other.refresh_from_db()
    assert choice.dietary == []  # a diet alone is a detail to clear
    assert other.dietary == ["kosher"]

    host_client.post(url, {"archive": "0"})
    plain.refresh_from_db()
    assert plain.application_note == ""
    # Nothing is left to blank: archiving again says nothing about volunteers.
    assert host_client.get(url).context["blank_count"] == 0
    _assert_log_has_no_values(plain)


#: What stays on a person when their tournament is archived: the record of who did what.
STAYS = {
    *("id", "tournament", "user", "first_name", "last_name", "status", "created_at"),
    *("league_type", "disciplines", "group_league", "general_volunteer", "accommodation_block"),
    *("applied_at", "applied_late", "join_link", "decided_by", "decided_at", "answered_at"),
    *(
        "handed_back_at",
        "info_asked_at",
        "chosen_at",
        "retraction_requested_at",
    ),
    *("note_changed_at", "referee_answers_changed_at", "wishes_changed_at"),
    *("privacy_notice", "privacy_notice_language", "privacy_notice_at"),
    *("retain_data_at", "other_events_at"),
}


def test_every_field_of_a_person_is_blanked_or_named_as_kept():
    """A new field says here, or in ``retention.BLANK``, what archiving does with it."""
    fields = {field.name for field in Person._meta.fields}
    assert fields - set(retention.BLANK) == STAYS


def _assert_log_has_no_values(plain):
    """The log keeps none of what archiving blanks (#692), from the application to the archive."""
    person = LogEntry.objects.filter(content_type__model="person", object_pk=plain.pk)
    windows = LogEntry.objects.filter(content_type__model="personavailability")
    assert windows.exists()
    logged = json.dumps(
        [(e.object_repr, e.changes_dict, e.additional_data) for e in [*person, *windows]]
    )
    purge = person.get(additional_data__operation="archive_purge", changes__has_key="dietary")
    assert purge.changes_dict["dietary_note"] == ["[redacted]", ""]
    for secret in (
        "ada@example.test",
        "ada@lovelace.test",
        "Maze judge 7",
        "vegan",
        "No nuts",
        "daughter",
        "Graz",
    ):
        assert secret not in logged
    sizes = {size for e in person for size in e.changes_dict.get("tshirt_size", [])}
    assert "[redacted]" in sizes and sizes <= {"[redacted]", "None", ""}
    for entry in windows:
        assert entry.object_repr == str(plain)
        times = {*entry.changes_dict["starts_at"], *entry.changes_dict["ends_at"]}
        assert times == {"None", "[redacted]"}


@pytest.mark.sweep
@pytest.mark.usefixtures("archive_deletes_data")
def test_the_database_forgets_the_travel_answers_when_older_code_archives(
    tournament, host_client, monkeypatch
):
    answers = {
        "availability_note": "Leaving at noon on Friday",
        "travelling_with_team": True,
        "team_name": "RoboOtters",
        "visa_letter": True,
        "staying_with_team": True,
        "arrival_at": timezone.now(),
        "departure_unknown": True,
    }
    for name in answers:
        monkeypatch.delitem(retention.BLANK, name)
    plain = PersonFactory(tournament=tournament, **answers)
    kept = PersonFactory(tournament=tournament, retain_data_at=timezone.now(), **answers)

    host_client.post(_archive_url(tournament), {"archive": "1"})

    plain.refresh_from_db()
    kept.refresh_from_db()
    assert not any(getattr(plain, name) for name in answers)
    assert {name: getattr(kept, name) for name in answers} == answers


@pytest.mark.sweep
@pytest.mark.usefixtures("archive_deletes_data")
def test_pre_registration_archive_forgets_the_symposium_answer_only_without_consent_and_the_blanking_query_follows_the_fields(
    tournament, host_client, monkeypatch
):
    monkeypatch.delitem(retention.BLANK, "symposium_attending")
    plain = PersonFactory(tournament=tournament, symposium_attending=True)
    kept = PersonFactory(
        tournament=tournament, symposium_attending=True, retain_data_at=timezone.now()
    )
    other = PersonFactory(symposium_attending=True)

    host_client.post(_archive_url(tournament), {"archive": "1"})

    plain.refresh_from_db()
    kept.refresh_from_db()
    other.refresh_from_db()
    assert not plain.symposium_attending
    assert kept.symposium_attending and other.symposium_attending

    # The blanking query follows the blanked fields and the warnings.
    person = _blanked_person(tournament, wishes_changed_at=timezone.now())
    assert not retention.people_to_blank(tournament).exists()
    # A field added to the blanked ones is looked for too.
    monkeypatch.setitem(retention.BLANK, "wishes_changed_at", None)
    assert list(retention.people_to_blank(tournament)) == [person]
    monkeypatch.delitem(retention.BLANK, "wishes_changed_at")
    person.wishes_changed_at = None
    person.save()
    assert not retention.people_to_blank(tournament).exists()
    # A warning quoting a value is left to blank on its own.
    _decide(person)
    assert list(retention.people_to_blank(tournament)) == [person]


@pytest.fixture
def archive_worker(monkeypatch, archive_deletes_data):
    # Archiving deletes data (archive_deletes_data). The previous worker looks for and clears
    # only the fields it knows. It still saves is_archived last, in the Django admin too.
    monkeypatch.delitem(retention.BLANK, "dietary")
    monkeypatch.delitem(retention.BLANK, "dietary_note")


@pytest.mark.sweep
@pytest.mark.usefixtures("archive_worker")
def test_archiving_in_the_django_admin_blanks_too_and_says_so(admin_client, tournament):
    """The blanking itself is the page's (its test above); here only the admin's own path."""
    plain = PersonFactory(tournament=tournament, email="ada@example.test", **DETAILS)
    _draft(tournament)
    diet = Person.objects.create(
        tournament=tournament, first_name="Bea", last_name="B", dietary_note="No nuts"
    )
    data = {
        "name": tournament.name,
        "slug": tournament.slug,
        "region": tournament.region or "",
        "description": tournament.description,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "is_archived": "on",
        "external_ref": "{}",
    }
    url = reverse("admin:core_tournament_change", args=[tournament.pk])
    response = admin_client.post(url, data, follow=True)
    assert response.redirect_chain, response.content.decode()[:2000]
    _assert_details_blanked(plain)
    assert not ApplicationDraft.objects.exists()
    assert any(m.level_tag == "warning" for m in response.context["messages"])
    diet.refresh_from_db()
    assert diet.dietary_note == ""  # a diet note alone is a detail to clear

    del data["is_archived"]
    admin_client.post(url, data, follow=True)
    tournament.refresh_from_db()
    assert not tournament.is_archived
    _assert_details_blanked(plain)  # unarchiving brings none of it back


def _blanked_person(tournament, **fields):
    person = PersonFactory(tournament=tournament, **fields)
    for name, blank in retention.BLANK.items():
        setattr(person, name, blank() if callable(blank) else blank)
    person.save()
    return person


class TestEarlierAnswers:
    """A new application starts from the boxes as they were ticked at the last tournament."""

    def _answered(self, user, days_ago, **ticked):
        at = timezone.now() - datetime.timedelta(days=days_ago)
        return make_applicant(
            tournament=TournamentFactory(),
            user=user,
            privacy_notice_at=at,
            answered_at=at,
            **{f"{name}_at": at for name in ticked},
        )

    @pytest.mark.sweep
    def test_the_volunteer_form_starts_from_the_latest_answers(
        self, client, volunteer, public_tournament
    ):
        def form():
            return client.get(volunteer_url(public_tournament)).context["form"]

        make_applicant(tournament=TournamentFactory(), user=volunteer)  # never answered: unticked
        self._answered(volunteer, 30, retain_data=True)
        self._answered(volunteer, 2, other_events=True)
        assert not form()["retain_data"].value()
        assert form()["other_events"].value()
        latest = self._answered(volunteer, 1, retain_data=True)
        assert form()["retain_data"].value()
        record_answers(latest, retain=False)  # a withdrawal is the latest answer
        assert not form()["retain_data"].value()

    @pytest.mark.sweep
    def test_the_join_form_starts_from_them_and_the_answer_stays_with_its_tournament(
        self, client, volunteer, tournament
    ):
        self._answered(volunteer, 2, retain_data=True)
        link = JoinLink.create_for(tournament, roles=[referee_role(tournament)])
        url = reverse("core:join_code", args=[link.code])
        assert client.get(url).context["form"]["retain_data"].value()

        names = {"first_name": "Grace", "last_name": "Hopper", **TICK}
        client.post(url, names)
        assert Person.objects.get(tournament=tournament).retain_data_at is None
        assert Person.objects.exclude(tournament=tournament).get().retain_data_at is not None
