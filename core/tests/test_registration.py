"""Cvent system registration (Shape 7, ``core.people.registration``): who is in the Cvent file and
in which columns, the button that records the file was sent, marking someone registered with
the saved text, the checklist step, the form's two questions and the way back from a revert."""

import csv
import io
import re

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from core.forms.join import REGISTRATION_FIELDS
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import ensure_volunteer_texts, volunteer_mail_log
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.checklist import checklist
from core.people.cvent_export import HEADERS, cvent_league, person_league
from core.people.models import Person
from core.people.registration import mark_registered
from core.people.registration_models import RegistrationCase
from core.people.service import give_role
from core.people.visa_models import VisaLettersBy
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
)
from core.tests.join_link_discipline_boundary_helpers import setup_link
from core.tests.migration_helpers import earlier_release
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from core.web.context_processors import nav
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

State = RegistrationCase.State


@pytest.fixture
def tour(public_tournament):
    public_tournament.approval_mode = ApprovalMode.INTERNATIONAL
    public_tournament.save(update_fields=["approval_mode"])
    return public_tournament


def _in_group(tour, user, kind, side=Side.LOCAL):
    group = ApprovalGroup.objects.create(
        tournament=tour, name=f"{kind} {side}", kind=kind, side=side
    )
    ApprovalGroupMember.objects.create(group=group, user=user)
    return user


@pytest.fixture
def intl_user(tour):
    """An international approver: the side that works the cases (Q4 B)."""
    return _in_group(tour, UserFactory(), ApprovalGroup.Kind.APPROVERS, Side.INTERNATIONAL)


@pytest.fixture
def intl(intl_user):
    return signed_in(intl_user)


def _accepted(tour, **fields):
    return PersonFactory(tournament=tour, status=Person.Status.APPROVED, **fields)


def _url(tour, name="tournament:registration"):
    return reverse(name, kwargs={"slug": tour.slug})


def _file(client, tour):
    return _download(client, _url(tour, "tournament:registration_export"))


def _download(client, url):
    response = client.get(url)
    assert response["Content-Disposition"].endswith('_volunteer_registration.csv"')
    return response.content


def _download_from_page(client, page):
    """Follow the rendered download link and keep the confirmation field from the same tab."""
    html = page.content.decode()
    url = re.search(r'href="([^"]+[?]download_id=[^"]+)"', html)[1]
    _download(client, url)
    return re.search(r'name="download_id" value="([^"]+)"', html)[1]


def test_a_file_is_out_of_date_once_someone_in_it_asks_for_a_letter(intl, tour):
    tour.visa_letters_by = VisaLettersBy.CVENT
    tour.save()
    person = _accepted(tour, registration_support=True)
    _download_from_page(intl, intl.get(_url(tour)))
    assert intl.get(_url(tour)).context["downloads"][0]["file_changed"] is False
    person.visa_letter = True
    person.save()
    assert intl.get(_url(tour)).context["downloads"][0]["file_changed"] is True


def test_a_file_from_before_the_letters_column_leaves_what_cvent_knows(intl, tour):
    person = _accepted(tour, registration_support=True, visa_letter=True)
    old = _download_from_page(intl, intl.get(_url(tour)))
    session = intl.session
    del session[f"cvent_downloads:{tour.pk}"][old]["letters"]
    session.save()
    new = _download_from_page(intl, intl.get(_url(tour)))

    for download_id in (new, old):
        intl.post(_url(tour), {"action": "sent", "download_id": download_id})
        assert RegistrationCase.objects.get(person=person).letter_passed_on


def _rows(content):
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))


def test_the_file_lists_accepted_volunteers_in_the_slot_managers_columns(intl, tour):
    asked = _accepted(tour, last_name="Asked", registration_support=True)
    added = _accepted(tour, last_name="Added")
    RegistrationCase.objects.create(person=added, added_by=None)
    sent = _accepted(tour, last_name="Sent", registration_support=True)
    RegistrationCase.objects.create(person=sent, state=State.SENT)
    done = _accepted(tour, last_name="Done", registration_support=True)
    RegistrationCase.objects.create(person=done, state=State.REGISTERED)
    _accepted(tour, last_name="Silent")
    PersonFactory(tournament=tour, status="applied", last_name="Waiting", registration_support=True)

    # Accepted volunteers who need it and are not registered.
    rows = _rows(_file(intl, tour))
    assert [row[0] for row in rows[1:]] == ["Added", "Asked", "Sent"]
    assert [row[HEADERS.index("CVENT_Status")] for row in rows[1:]] == [
        "Pending",
        "Pending",
        "Processing",
    ]
    # Downloading records nothing: no case was made for the one who only asked.
    assert not RegistrationCase.objects.filter(person=asked).exists()

    # The columns, the league of the one role, and a volunteer with roles in two sports having none.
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

    content = _file(intl, tour)
    assert content.startswith("\ufeff".encode())
    assert b'"Last Name","First Name"' in content and content.count(b"\r\n") == 6
    header, *people = _rows(content)
    assert header == list(HEADERS)
    by_name = {row[0]: dict(zip(HEADERS, row, strict=True)) for row in people}
    row = by_name["'=HYPERLINK(1)"]
    assert (row["First Name"], row["Email Address"]) == ("Ann", "ann@example.test")
    assert row["RoboCup League"] == "RoboCupJunior - Rescue League - Line"
    assert row["Work Country"] == "USA"
    assert (row["Registration Type"], row["RoboCup Organization Type"]) == (
        "RoboCup Organization",
        "Junior Volunteer",
    )
    assert row["File"].endswith("_volunteer_registration.csv")
    # No role: just RoboCupJunior; no country: empty.
    assert (by_name["Nowhere"]["RoboCup League"], by_name["Nowhere"]["Work Country"]) == (
        "RoboCupJunior",
        "",
    )
    give_role(person, RoleFactory(tournament=tour, sport="soccer"))
    assert person_league(person) == "RoboCupJunior"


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


def test_the_download_records_sent_and_removes_the_people_the_file_listed(intl, intl_user, tour):
    # Recording before any download sends nobody.
    early = _accepted(tour, registration_support=True)
    response = intl.post(_url(tour), {"action": "sent"})
    assert [str(m) for m in get_messages(response.wsgi_request)] == [
        "Download the Cvent file first."
    ]
    assert not RegistrationCase.objects.filter(person=early).exists()
    early.delete()

    # Confirming sends only the people in the downloaded file.
    listed = _accepted(tour, registration_support=True)
    done = _accepted(tour, registration_support=True)
    RegistrationCase.objects.create(person=done, state=State.REGISTERED)
    waiting = PersonFactory(tournament=tour, status="applied", registration_support=True)
    silent = _accepted(tour)

    first = _download_from_page(intl, intl.get(_url(tour)))
    # Accepted and added after the first download, then exported in another tab.
    waiting.status = Person.Status.APPROVED
    waiting.save(update_fields=["status"])
    intl.post(_url(tour), {"action": "add", "person": silent.pk})
    second_tab = intl.get(_url(tour))
    assert second_tab.context["downloads"][0]["file_changed"] is True
    second = _download_from_page(intl, second_tab)
    # A duplicate tab with the first link must not replace its original snapshot.
    intl.get(_url(tour, "tournament:registration_export"), {"download_id": first})
    intl.post(_url(tour), {"action": "sent", "download_id": first})

    listed.refresh_from_db()
    assert (listed.registration.state, listed.registration.sent_by) == (State.SENT, intl_user)
    assert RegistrationCase.objects.get(person=done).state == State.REGISTERED
    assert not RegistrationCase.objects.filter(person=waiting).exists()
    assert RegistrationCase.objects.get(person=silent).state == State.REQUESTED
    # The record used up the download: a second click records nothing.
    intl.post(_url(tour), {"action": "sent", "download_id": first})
    assert RegistrationCase.objects.filter(state=State.SENT).count() == 1
    intl.post(_url(tour), {"action": "sent", "download_id": second})
    assert RegistrationCase.objects.get(person=waiting).state == State.SENT
    assert RegistrationCase.objects.get(person=silent).state == State.SENT

    # An added volunteer comes off again until the file was sent; asking is on the list already.
    added, asked = _accepted(tour), _accepted(tour, registration_support=True)
    for person in (added, asked):
        intl.post(_url(tour), {"action": "add", "person": person.pk})
    assert RegistrationCase.objects.get(person=added).added_by == intl_user
    assert not RegistrationCase.objects.filter(person=asked).exists()
    intl.post(_url(tour), {"action": "remove", "person": added.pk})
    assert not RegistrationCase.objects.filter(person=added).exists()
    intl.post(_url(tour), {"action": "add", "person": added.pk})
    download_id = _download_from_page(intl, intl.get(_url(tour)))
    intl.post(_url(tour), {"action": "sent", "download_id": download_id})
    intl.post(_url(tour), {"action": "remove", "person": added.pk})
    assert RegistrationCase.objects.get(person=added).state == State.SENT

    # Every symposium answer is counted.
    only = _accepted(tour, last_name="Only", symposium_attending=True)
    both = _accepted(tour, last_name="Both", symposium_attending=True, registration_support=True)
    assert intl.get(_url(tour)).context["symposium"] == [both, only]


def test_marking_registered_sends_the_saved_text_once(
    intl, intl_user, tour, monkeypatch, django_capture_on_commit_callbacks
):
    text = ensure_volunteer_texts(tour)[MailTemplate.Purpose.CVENT_REGISTERED]
    text.subject = "In Cvent now"
    text.save()
    person = _accepted(tour, email="reg@example.test", registration_support=True)
    # Only someone on the list can be marked registered.
    silent = _accepted(tour)
    intl.post(_url(tour), {"action": "registered", "person": silent.pk})
    assert not RegistrationCase.objects.exists()
    assert not mail.outbox

    with django_capture_on_commit_callbacks(execute=True):
        intl.post(_url(tour), {"action": "registered", "person": person.pk})
    again = intl.post(_url(tour), {"action": "registered", "person": person.pk})
    assert [str(m) for m in get_messages(again.wsgi_request)][-1] == (
        f"{person.full_name} is registered already."
    )
    case = RegistrationCase.objects.get(person=person)
    assert (case.state, case.registered_by) == (State.REGISTERED, intl_user)
    assert [(m.to, m.subject) for m in mail.outbox] == [(["reg@example.test"], "In Cvent now")]

    # Two clicks at once register and send once: both requests read the case as sent before
    # either saved; the second, once it holds the person's lock, reads the case again.
    mail.outbox.clear()
    twice = _accepted(tour, email="twice@example.test", registration_support=True)
    RegistrationCase.objects.create(person=twice, state=State.SENT)
    first, second = (Person.objects.select_related("registration").get(pk=twice.pk) for _ in "ab")
    outcomes = []
    with django_capture_on_commit_callbacks(execute=True):
        changed = [mark_registered(copy, intl_user, outcomes.append) for copy in (first, second)]
    assert changed == [True, False]
    assert outcomes == [True]
    assert [m.to for m in mail.outbox] == [["twice@example.test"]]

    # A failed registered mail can be sent again once.
    mail.outbox.clear()
    retry = _accepted(tour, email="again@example.test", registration_support=True)

    def down(backend, messages):
        raise OSError("mail server down")

    with monkeypatch.context() as broken, django_capture_on_commit_callbacks(execute=True):
        broken.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", down)
        intl.post(_url(tour), {"action": "registered", "person": retry.pk})
    assert 'value="resend"' in intl.get(_url(tour)).content.decode()
    # The second click finds the first one's mail on its way and sends nothing.
    with django_capture_on_commit_callbacks(execute=True):
        intl.post(_url(tour), {"action": "resend", "person": retry.pk})
        intl.post(_url(tour), {"action": "resend", "person": retry.pk})
    assert [m.to for m in mail.outbox] == [["again@example.test"]]
    # Both tries are in the e-mail send log, newest first.
    assert [m.status for m in volunteer_mail_log(tour)][:2] == [
        OutboundEmail.Status.SENT,
        OutboundEmail.Status.ERROR,
    ]
    assert 'value="resend"' not in intl.get(_url(tour)).content.decode()

    # A regular tournament records nothing.
    tour.approval_mode = ApprovalMode.REGULAR
    tour.save(update_fields=["approval_mode"])
    regular = _accepted(tour, registration_support=True)
    count = RegistrationCase.objects.count()
    assert intl.post(_url(tour), {"action": "registered", "person": regular.pk}).status_code == 403
    assert RegistrationCase.objects.count() == count


@pytest.mark.sweep
def test_only_the_international_side_works_the_cases(tour):
    """The junior execs and the organizer are pinned by the access matrix (registration.py)."""
    for who, allowed in [
        ("international approver", True),
        ("local approver", False),
    ]:
        user = {
            "international approver": lambda: _in_group(
                tour, UserFactory(), ApprovalGroup.Kind.APPROVERS, Side.INTERNATIONAL
            ),
            "local approver": lambda: _in_group(tour, UserFactory(), ApprovalGroup.Kind.APPROVERS),
        }[who]()
        client = signed_in(user)
        RegistrationCase.objects.all().delete()
        person = _accepted(tour, registration_support=True)
        for name in ("tournament:registration", "tournament:registration_export"):
            assert client.get(_url(tour, name)).status_code == (200 if allowed else 403), who
        client.post(_url(tour), {"action": "add", "person": _accepted(tour).pk})
        client.post(_url(tour), {"action": "registered", "person": person.pk})
        assert RegistrationCase.objects.exists() is allowed, who
        if allowed:  # a case worker gains only registration access
            assert client.get(_url(tour, "tournament:people")).status_code in (403, 404), who

    # Case work is hidden from an unrelated user (the tournament itself is private).
    tour.is_public = False
    tour.save(update_fields=["is_public"])
    outsider = signed_in(UserFactory())
    assert outsider.get(_url(tour)).status_code == 404
    assert outsider.get(_url(tour, "tournament:registration_export")).status_code == 404


def test_the_sidebar_links_the_page_for_the_international_side_only(intl, tour):
    shown = intl.get(_url(tour)).context["nav_people"]
    assert [(item["label"], item["active"]) for item in shown] == [("Cvent registration", True)]

    host = signed_in(make_caller("host", tour))
    labels = [
        item["label"] for item in host.get(_url(tour, "tournament:people")).context["nav_people"]
    ]
    assert "Everyone" in labels and "Cvent registration" not in labels

    # A junior exec who is also an international approver: Roles and Cvent registration come
    # from one look at their groups.
    user = _in_group(tour, UserFactory(), ApprovalGroup.Kind.JUNIOR_EXECS)
    ApprovalGroupMember.objects.create(
        group=ApprovalGroup.objects.get(tournament=tour, side=Side.INTERNATIONAL), user=user
    )
    path = _url(tour, "tournament:dashboard")
    request = RequestFactory().get(path)
    request.user, request.resolver_match = user, resolve(path)
    with CaptureQueriesContext(connection) as queries:
        shown = nav(request)["nav_people"]
    assert [item["label"] for item in shown] == ["Roles", "Cvent registration"]
    sql = [query["sql"] for query in queries.captured_queries]
    assert sum('"core_approvalgroupmember"' in statement for statement in sql) == 1


def _steps(tour, user):
    return {row["step"].key: row["state"] for row in checklist(tour, user)}


def test_the_checklist_step_shows_for_who_asked_or_was_added(tour, intl):
    asked = make_applicant(
        tournament=tour, status="approved", registration_support=True, referee=False
    )
    silent = make_applicant(tournament=tour, status="approved", referee=False)
    assert _steps(tour, asked.user)["cvent"] == "waiting"
    assert "cvent" not in _steps(tour, silent.user)

    intl.post(_url(tour), {"action": "add", "person": silent.pk})
    assert _steps(tour, silent.user)["cvent"] == "waiting"
    intl.post(_url(tour), {"action": "registered", "person": asked.pk})
    assert _steps(tour, asked.user)["cvent"] == "done"

    tour.approval_mode = ApprovalMode.REGULAR
    tour.save(update_fields=["approval_mode"])
    assert "cvent" not in _steps(tour, asked.user)


@pytest.mark.sweep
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
            "visa_letter": "on",
        },
    )

    assert response.status_code == 302
    person = Person.objects.get(user=volunteer)
    asked = mode == ApprovalMode.INTERNATIONAL
    answers = (person.registration_support, person.symposium_attending, person.visa_letter)
    assert answers == (asked, asked, asked)


@pytest.mark.parametrize("auto", [True, False])
def test_a_join_link_keeps_an_accepted_volunteers_answers(client, auto):
    # An accepted volunteer who follows another sport's link sends the boxes as the page shows
    # them: an untouched box must keep its answer, or they drop off the Cvent list.
    tournament, _, _, link, user = setup_link(client, "rescue", auto)
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    person = _accepted(
        tournament,
        user=user,
        email=user.email,
        first_name="Ava",
        last_name="Helper",
        registration_support=True,
        symposium_attending=True,
    )
    url = reverse("core:join_code", args=[link.code])

    form = client.get(url).context["form"]
    shown = {name: "on" for name in REGISTRATION_FIELDS if form[name].value()}
    sent = client.post(url, {"first_name": "Ava", "last_name": "Helper", **TICK, **shown})

    assert sent.status_code == 302
    person.refresh_from_db()
    assert (person.registration_support, person.symposium_attending) == (True, True)


@pytest.mark.sweep  # a migration test: it replays the pre-registration schema
@pytest.mark.skipif(connection.vendor != "postgresql", reason="Production PostgreSQL constraints")
def test_previous_release_deletes_only_the_departing_volunteers_case(tour):
    """Use the pre-registration collector. It knows neither the case nor its staff links."""
    old = earlier_release("0010_onsite")
    staff = UserFactory()
    leaving = _accepted(tour)
    staying = _accepted(tour, registration_support=True, symposium_attending=True)
    RegistrationCase.objects.create(person=leaving)
    case = RegistrationCase.objects.create(
        person=staying, state=State.REGISTERED, added_by=staff, sent_by=staff, registered_by=staff
    )

    old.get_model("core", "Person").objects.filter(pk=leaving.pk).delete()
    old.get_model(staff._meta.label).objects.filter(pk=staff.pk).delete()
    assert not RegistrationCase.objects.filter(person=leaving).exists()
    case.refresh_from_db()
    staying.refresh_from_db()
    assert (case.added_by_id, case.sent_by_id, case.registered_by_id) == (None, None, None)
    assert case.state == State.REGISTERED
    assert staying.registration_support and staying.symposium_attending

    old.get_model("core", "Tournament").objects.filter(pk=tour.pk).delete()
    assert not RegistrationCase.objects.filter(pk=case.pk).exists()
