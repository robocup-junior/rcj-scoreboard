"""Cvent system registration (Shape 7, ``core.people.registration``): who is in the Cvent file and
in which columns, the button that records the file was sent, marking someone registered with
the saved text, the checklist step and the form's two questions."""

import csv
import io

import pytest
from django.core import mail
from django.urls import reverse

from core.mail.models import MailTemplate
from core.mail.volunteer_texts import ensure_volunteer_texts
from core.people.approval_models import ApprovalMode
from core.people.checklist import checklist
from core.people.cvent_export import HEADERS, cvent_league
from core.people.models import Person
from core.people.registration_models import RegistrationCase
from core.people.service import give_role
from core.tests.factories import LeagueFactory, PersonFactory, RoleFactory, make_applicant
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

State = RegistrationCase.State


@pytest.fixture
def tour(public_tournament):
    public_tournament.approval_mode = ApprovalMode.INTERNATIONAL
    public_tournament.save(update_fields=["approval_mode"])
    return public_tournament


@pytest.fixture
def host_user(tour):
    return make_caller("host", tour)


@pytest.fixture
def host(host_user):
    return signed_in(host_user)


def _accepted(tour, **fields):
    return PersonFactory(tournament=tour, status=Person.Status.APPROVED, **fields)


def _url(tour, name="tournament:registration"):
    return reverse(name, kwargs={"slug": tour.slug})


def _file(client, tour):
    response = client.get(_url(tour, "tournament:registration_export"))
    assert response["Content-Disposition"].endswith('_volunteer_registration.csv"')
    return response.content


def _rows(content):
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))


def test_the_file_lists_accepted_volunteers_who_need_it_and_are_not_registered(host, tour):
    asked = _accepted(tour, last_name="Asked", registration_support=True)
    added = _accepted(tour, last_name="Added")
    RegistrationCase.objects.create(person=added, added_by=None)
    sent = _accepted(tour, last_name="Sent", registration_support=True)
    RegistrationCase.objects.create(person=sent, state=State.SENT)
    done = _accepted(tour, last_name="Done", registration_support=True)
    RegistrationCase.objects.create(person=done, state=State.REGISTERED)
    _accepted(tour, last_name="Silent")
    PersonFactory(tournament=tour, status="applied", last_name="Waiting", registration_support=True)

    rows = _rows(_file(host, tour))

    assert [row[0] for row in rows[1:]] == ["Added", "Asked", "Sent"]
    assert [row[-1] for row in rows[1:]] == ["Pending", "Pending", "Processing"]
    # Downloading records nothing: no case was made for the one who only asked.
    assert not RegistrationCase.objects.filter(person=asked).exists()


def test_the_file_has_the_slot_managers_columns(host, tour):
    rescue = LeagueFactory(tournament=tour, name="Rescue Line", league_type="rescue")
    person = _accepted(
        tour,
        first_name="Ann",
        last_name="=HYPERLINK(1)",
        email="ann@example.test",
        country="US",
        registration_support=True,
    )
    give_role(person, RoleFactory(tournament=tour, league=rescue))
    _accepted(tour, last_name="Nowhere", country="", registration_support=True)

    content = _file(host, tour)

    assert content.startswith("\ufeff".encode())
    assert b'"Last Name","First Name"' in content and content.count(b"\r\n") == 3
    header, ann, nowhere = _rows(content)
    assert header == list(HEADERS)
    row = dict(zip(HEADERS, ann, strict=True))
    assert row["Last Name"] == "'=HYPERLINK(1)"
    assert (row["First Name"], row["Email Address"]) == ("Ann", "ann@example.test")
    assert row["RoboCup League"] == "RoboCupJunior - Rescue League - Line"
    assert row["Work Country"] == "USA"
    assert (row["Registration Type"], row["RoboCup Organization Type"]) == (
        "RoboCup Organization",
        "Junior Volunteer",
    )
    assert row["File"].endswith("_volunteer_registration.csv")
    other = dict(zip(HEADERS, nowhere, strict=True))
    # No role: just RoboCupJunior; no country: empty.
    assert (other["RoboCup League"], other["Work Country"]) == ("RoboCupJunior", "")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Rescue Line", "RoboCupJunior - Rescue League - Line"),
        ("RoboCupJunior - Soccer - Vision", "RoboCupJunior - Soccer League - Vision"),
        ("soccer league", "RoboCupJunior - Soccer League"),
        ("On Stage League", "RoboCupJunior - OnStage League"),
        ("rescue-simulation", "RoboCupJunior - Rescue League - Simulation"),
        ("Soccer Lightweight", "RoboCupJunior - Soccer Lightweight"),
        ("RoboCupJunior", "RoboCupJunior"),
    ],
)
def test_league_names_take_cvents_form(name, expected):
    assert cvent_league(name) == expected


def test_confirming_sends_only_the_listed_requested_volunteers(host, host_user, tour):
    listed = _accepted(tour, registration_support=True)
    later = _accepted(tour, registration_support=True)
    done = _accepted(tour, registration_support=True)
    RegistrationCase.objects.create(person=done, state=State.REGISTERED)
    waiting = PersonFactory(tournament=tour, status="applied", registration_support=True)

    host.post(_url(tour), {"action": "sent", "person": [listed.pk, done.pk, waiting.pk, "x"]})

    listed.refresh_from_db()
    assert (listed.registration.state, listed.registration.sent_by) == (State.SENT, host_user)
    assert RegistrationCase.objects.get(person=done).state == State.REGISTERED
    # Who joined the list after the page was loaded and who is not accepted stay as they were.
    assert not RegistrationCase.objects.filter(person__in=[later, waiting]).exists()


def test_marking_registered_sends_the_saved_text_once(host, host_user, tour):
    text = ensure_volunteer_texts(tour)[MailTemplate.Purpose.CVENT_REGISTERED]
    text.subject = "In Cvent now"
    text.save()
    person = _accepted(tour, email="reg@example.test", registration_support=True)

    for _ in range(2):
        host.post(_url(tour), {"action": "registered", "person": person.pk})

    case = RegistrationCase.objects.get(person=person)
    assert (case.state, case.registered_by) == (State.REGISTERED, host_user)
    assert [(m.to, m.subject) for m in mail.outbox] == [(["reg@example.test"], "In Cvent now")]


def test_only_someone_on_the_list_can_be_marked_registered(host, tour):
    silent = _accepted(tour)

    host.post(_url(tour), {"action": "registered", "person": silent.pk})

    assert not RegistrationCase.objects.exists()
    assert not mail.outbox


def test_an_added_volunteer_comes_off_again_until_the_file_was_sent(host, host_user, tour):
    added, asked = _accepted(tour), _accepted(tour, registration_support=True)
    for person in (added, asked):
        host.post(_url(tour), {"action": "add", "person": person.pk})
    assert RegistrationCase.objects.get(person=added).added_by == host_user
    # Someone who asked is on the list already: adding makes no case.
    assert not RegistrationCase.objects.filter(person=asked).exists()

    host.post(_url(tour), {"action": "remove", "person": added.pk})
    assert not RegistrationCase.objects.filter(person=added).exists()

    host.post(_url(tour), {"action": "add", "person": added.pk})
    host.post(_url(tour), {"action": "sent", "person": [added.pk]})
    host.post(_url(tour), {"action": "remove", "person": added.pk})
    assert RegistrationCase.objects.get(person=added).state == State.SENT


def test_a_regular_tournament_records_nothing(host, tour):
    tour.approval_mode = ApprovalMode.REGULAR
    tour.save(update_fields=["approval_mode"])
    person = _accepted(tour, registration_support=True)

    host.post(_url(tour), {"action": "registered", "person": person.pk})

    assert not RegistrationCase.objects.exists()


def _steps(tour, user):
    return {row["step"].key: row["state"] for row in checklist(tour, user)}


def test_the_checklist_step_shows_for_who_asked_or_was_added(tour, host):
    asked = make_applicant(
        tournament=tour, status="approved", registration_support=True, referee=False
    )
    silent = make_applicant(tournament=tour, status="approved", referee=False)
    assert _steps(tour, asked.user)["cvent"] == "waiting"
    assert "cvent" not in _steps(tour, silent.user)

    host.post(_url(tour), {"action": "add", "person": silent.pk})
    assert _steps(tour, silent.user)["cvent"] == "waiting"
    host.post(_url(tour), {"action": "registered", "person": asked.pk})
    assert _steps(tour, asked.user)["cvent"] == "done"

    tour.approval_mode = ApprovalMode.REGULAR
    tour.save(update_fields=["approval_mode"])
    assert "cvent" not in _steps(tour, asked.user)


@pytest.mark.parametrize("mode", [ApprovalMode.INTERNATIONAL, ApprovalMode.REGULAR])
def test_the_form_asks_only_an_international_tournaments_volunteers(client, volunteer, tour, mode):
    tour.approval_mode = mode
    tour.save(update_fields=["approval_mode"])
    runner = RoleFactory(tournament=tour, name="Runner")

    response = client.post(
        volunteer_url(tour),
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            **TICK,
            **wishes(runner),
            "registration_support": "on",
            "symposium_attending": "on",
        },
    )

    assert response.status_code == 302
    person = Person.objects.get(user=volunteer)
    asked = mode == ApprovalMode.INTERNATIONAL
    assert (person.registration_support, person.symposium_attending) == (asked, asked)
