"""Registration at an international event: the Cvent file and the list that comes back, for the
organizers (``core.people.registration``)."""

import csv
import datetime
import io

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address, ensure_volunteer_texts
from core.models import RegistrationCase
from core.people.accommodation import awaits_registration
from core.people.approval_models import ApprovalMode
from core.people.checklist import checklist
from core.people.cvent_export import HEADERS, cvent_league, person_league
from core.people.models import Person
from core.people.registration import (
    case_rows,
    confirm_sent,
    mark_registered,
    remind_due,
    set_state,
    state_of,
    symposium_people,
)
from core.people.registration_models import RegistrationCase as Case
from core.people.service import give_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    loc_member,
)
from core.tests.join_link_discipline_boundary_helpers import setup_link
from core.tests.volunteer_form_helpers import TICK
from core.views.registration import page_leagues

pytestmark = pytest.mark.django_db
State = Case.State
Purpose = MailTemplate.Purpose


@pytest.fixture
def event(public_tournament):
    public_tournament.approval_mode = ApprovalMode.INTERNATIONAL
    public_tournament.visa_letters_offered = True
    public_tournament.cvent_due_on = timezone.localdate() + datetime.timedelta(days=5)
    public_tournament.save()
    return public_tournament


def accepted(event, **fields):
    return PersonFactory(
        tournament=event, status="approved", **{"region": "japan", "country": "", **fields}
    )


def url(event, name="registration"):
    return reverse(f"tournament:{name}", kwargs={"slug": event.slug})


def state(person):
    return state_of(type(person).objects.get(pk=person.pk))


def mailed(person, purpose):
    rows = OutboundEmail.objects.filter(to_email=address(person))
    return sum(purpose.value in row.types for row in rows)


def file_rows(client, event):
    page = client.get(url(event))
    download = client.get(
        url(event, "registration_export"), {"download_id": page.context["download_id"]}
    )
    content = b"".join(download) if download.streaming else download.content
    rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    return page.context["download_id"], list(rows)


def test_the_file_lists_who_registers_in_cvent(event, host_client):
    loc_member(event, "australia")
    abroad = accepted(event, visa_letter=True)
    accepted(event, region="australia")  # local: the LOC registers them
    accepted(event, travelling_with_team=True)  # registers with the team
    done = accepted(event)
    RegistrationCase.objects.create(person=done, state=State.REGISTERED)
    PersonFactory(tournament=event, status="applied", region="japan")
    listed = [row.person for row in case_rows(event, open_only=True)]
    assert abroad in listed
    assert done not in listed
    assert not [p for p in listed if p.region == "australia" or p.travelling_with_team]


def test_after_the_upload_they_are_in_cvent_and_told_to_register(event, host_client):
    person = accepted(event)
    download_id, rows = file_rows(host_client, event)
    assert address(person) in [row["Email Address"] for row in rows]
    assert rows[0]["Work Country"] == "Japan"  # from their region: nobody asks for the country
    host_client.post(url(event), {"action": "sent", "download_id": download_id})
    assert state(person) == State.SENT
    assert mailed(person, Purpose.CVENT_INVITED) == 1
    event.registration_reminder_days = 7
    assert remind_due(event, timezone.now()) == 0  # that email named the day


def test_who_is_registered_again_gets_no_second_email(event, django_capture_on_commit_callbacks):
    person = accepted(event)
    for _again in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            assert mark_registered(person, None, lambda went: None)
        set_state(person, State.REQUESTED, None)
    assert mailed(person, Purpose.CVENT_REGISTERED) == 1


def test_a_problem_stays_out_of_cvent_until_an_organizer_settles_it(event, host_client):
    person = accepted(event, user=UserFactory())
    RegistrationCase.objects.create(person=person, state=State.PROBLEM, problem="Another name")
    assert case_rows(event, open_only=True) == []
    # Neither does a file from before the problem was found.
    assert confirm_sent(event, [person.pk], [], None) == 0
    assert state(person) == State.PROBLEM
    [step] = [row for row in checklist(event, person.user) if row["step"].key == "cvent"]
    assert "are checking your registration" in str(step["detail"])
    host_client.post(url(event), {"action": "reset", "person": person.pk})
    assert [row.person for row in case_rows(event, open_only=True)] == [person]


@pytest.mark.parametrize("worked", [False, True], ids=["no case yet", "in Cvent"])
@pytest.mark.parametrize("action", ["reset", "not_needed", "more_time"])
def test_an_action_on_a_row_that_changed_since_is_refused(event, host_client, action, worked):
    person = accepted(event)
    if worked:
        RegistrationCase.objects.create(person=person, state=State.SENT)
    [row] = host_client.get(url(event)).context["rows"]
    mark_registered(person, None, lambda went: None)
    data = {"action": action, "person": person.pk, "due_on": event.cvent_due_on}
    assert host_client.post(url(event), {**data, "token": row.token}).status_code == 409
    case = RegistrationCase.objects.get()
    assert case.state == State.REGISTERED and case.registered_at and not case.due_on


def upload_list(client, event, content):
    upload = SimpleUploadedFile("list.csv", content, content_type="text/csv")
    page = client.post(url(event), {"action": "import", "list": upload}, follow=True)
    return page.content.decode()


def test_the_list_from_cvent_registers_who_matches_and_names_the_rest(event, host_client):
    waits = accepted(event)
    right = accepted(event, first_name="Ada", last_name="Lovelace")
    wrong = accepted(event, first_name="Grace", last_name="Hopper")
    content = (
        "First Name,Last Name,Email Address,Registration Status\n"
        f"Ada,Lovelace,{address(right)},Accepted\nAda,L.,{address(right)},Accepted\n"
        f"Someone,Else,{address(wrong)},\n{waits.first_name},x,{address(waits)},Waitlisted\n"
        "No,Body,nobody@example.test,Accepted\n"
    )
    page = upload_list(host_client, event, content.encode())
    # The second row of one person does not undo the first.
    assert (state(right), state(wrong)) == (State.REGISTERED, State.PROBLEM)
    assert state(waits) == State.REQUESTED  # not a status of someone registered
    assert "nobody@example.test" in page and "Waitlisted (1)" in page
    first = host_client.get(url(event)).context["rows"][0]
    assert first.person == wrong
    assert first.mismatch == {"what": "Name", "ours": "Grace Hopper", "cvent": "Someone Else"}


def test_the_lists_are_filtered_and_name_the_leagues_short(event, league, host_client):
    asks = accepted(event, first_name="Ada", visa_letter=True, group_league=league)
    done = accepted(event, region="germany")
    RegistrationCase.objects.create(person=done, state=State.REGISTERED)
    for query, found in (
        ({"q": "ada"}, asks),
        ({"league": league.pk}, asks),
        ({"region": "germany"}, done),
        ({"letter": "asked"}, asks),
        ({"state": "registered"}, done),
    ):
        rows = host_client.get(url(event), query).context["rows"]
        assert [row.person for row in rows] == [found], query
    assert page_leagues(asks) == {str(league.pk): league.name}


def test_several_in_cvent_are_reminded_at_once(event, host_client):
    people = [accepted(event) for _ in range(3)]
    for person in people:
        RegistrationCase.objects.create(person=person, state=State.SENT)
    data = {"action": "remind_many", "cvent_people": [person.pk for person in people[:2]]}
    host_client.post(url(event), data)
    assert [mailed(person, Purpose.REGISTRATION_REMINDER) for person in people] == [1, 1, 0]


def test_the_symposium_lists_only_the_accepted(event):
    here = accepted(event, symposium_attending=True)
    PersonFactory(tournament=event, status="applied", symposium_attending=True)
    assert list(symposium_people(event)) == [here]


@pytest.mark.parametrize(
    "content",
    [
        b"Email Address\nada@example.test\x00\n",
        b"Email Address\n" + b"a" * 200_000,
        b"Email Address,Status of invitee\nada@example.test,Declined\n",
        b"\xff\xfe",
        b"",
    ],
)
def test_a_list_that_cannot_be_read_says_so_and_registers_nobody(event, host_client, content):
    person = accepted(event, email="ada@example.test")
    assert "alert-danger" in upload_list(host_client, event, content)
    assert state(person) == State.REQUESTED


def test_local_volunteers_have_no_registration_here(event, client, host_client):
    client.force_login(loc_member(event, "australia"))
    local, abroad = accepted(event, region="australia"), accepted(event)
    event.approval_groups.create(name="Everyone", region="global")  # from before
    unlisted = accepted(event, region="global")  # "My country is not listed"
    assert client.get(url(event)).status_code == 403
    host_client.post(url(event), {"action": "registered", "person": local.pk})
    states = [State.NOT_NEEDED, State.REQUESTED, State.REQUESTED]
    assert [state(p) for p in (local, abroad, unlisted)] == states
    listed = [row.person for row in case_rows(event)]
    assert abroad in listed and local not in listed
    # So their bed waits for nothing.
    assert not awaits_registration(local) and awaits_registration(abroad)


def test_a_reminder_goes_out_once_per_deadline_and_nobody_is_withdrawn_after_it(event):
    event.registration_reminder_days = 7
    event.save()
    person = accepted(event)
    RegistrationCase.objects.create(person=person, state=State.SENT)
    for _again in range(2):
        remind_due(event, timezone.now())
    assert mailed(person, Purpose.REGISTRATION_REMINDER) == 1
    event.cvent_due_on += datetime.timedelta(days=20)
    event.save()
    for days in (0, 20):
        remind_due(event, timezone.now() + datetime.timedelta(days=days))
    assert mailed(person, Purpose.REGISTRATION_REMINDER) == 2
    event.cvent_due_on = timezone.localdate() - datetime.timedelta(days=3)
    event.save()
    remind_due(event, timezone.now())
    person.refresh_from_db()
    assert person.status == "approved"
    assert [row.person for row in case_rows(event) if row.overdue] == [person]


def test_more_time_is_for_one_volunteer(event, host_client):
    event.cvent_due_on = timezone.localdate() - datetime.timedelta(days=3)
    event.save()
    one, other = accepted(event), accepted(event)
    later = timezone.localdate() + datetime.timedelta(days=9)
    host_client.post(
        url(event), {"action": "more_time", "person": one.pk, "due_on": later.isoformat()}
    )
    assert [row.person for row in case_rows(event) if row.overdue] == [other]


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


@pytest.mark.parametrize("auto", [True, False])
def test_a_join_link_keeps_an_accepted_volunteers_answers(client, auto):
    # An accepted volunteer who follows another sport's link sends the boxes as the page shows
    # them: an untouched box must keep its answer, or Cvent no longer hears of it.
    tournament, _, _, link, user = setup_link(client, "rescue", auto)
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.visa_letters_offered = tournament.symposium_enabled = True
    tournament.save()
    person = PersonFactory(
        tournament=tournament,
        status="approved",
        user=user,
        email=user.email,
        first_name="Ava",
        last_name="Helper",
        region="australia",
        visa_letter=True,
        symposium_attending=True,
    )
    page = reverse("core:join_code", args=[link.code])

    form = client.get(page).context["form"]
    asked = ("visa_letter", "symposium_attending")
    shown = {name: "on" for name in asked if form[name].value()}
    sent = client.post(
        page, {"first_name": "Ava", "last_name": "Helper", "region": "australia", **TICK, **shown}
    )

    assert sent.status_code == 302
    person.refresh_from_db()
    assert person.visa_letter and person.symposium_attending


def test_the_file_has_cvents_columns_and_no_cell_that_runs_a_formula(event, host_client):
    line = LeagueFactory(tournament=event, name="Rescue Line", league_type="rescue")
    person = accepted(
        event, first_name="Ann", last_name="=HYPERLINK(1)", country="US", group_league=None
    )
    give_role(person, RoleFactory(tournament=event, league=line))
    accepted(event, last_name="Nowhere", region="")

    _download_id, rows = file_rows(host_client, event)

    assert [list(row) for row in rows] == [list(HEADERS)] * 2
    by_name = {row["Last Name"]: row for row in rows}
    row = by_name["'=HYPERLINK(1)"]
    assert (row["First Name"], row["Work Country"]) == ("Ann", "USA")
    assert row["RoboCup League"] == "RoboCupJunior - Rescue League - Line"
    assert row["Registration Type"] == "RoboCup Organization"
    # No role: just RoboCupJunior; no country and no region: empty.
    nowhere = by_name["Nowhere"]
    assert (nowhere["RoboCup League"], nowhere["Work Country"]) == ("RoboCupJunior", "")
    give_role(person, RoleFactory(tournament=event, sport="soccer"))
    assert person_league(person) == "RoboCupJunior"  # roles in two sports


def test_marking_registered_sends_the_saved_text_once(
    event, host_client, monkeypatch, django_capture_on_commit_callbacks
):
    text = ensure_volunteer_texts(event)[Purpose.CVENT_REGISTERED]
    text.subject = "In Cvent now"
    text.save()
    twice = accepted(event)
    # Two clicks at once: both read the case before either saved.
    first, second = (Person.objects.get(pk=twice.pk) for _ in "ab")
    with django_capture_on_commit_callbacks(execute=True):
        changed = [mark_registered(copy, None, lambda went: None) for copy in (first, second)]
    assert changed == [True, False]
    assert [(m.to, m.subject) for m in mail.outbox] == [([address(twice)], "In Cvent now")]

    # One that could not be sent goes out again, once.
    mail.outbox.clear()
    retry = accepted(event)

    def down(backend, messages):
        raise OSError("mail server down")

    with monkeypatch.context() as broken, django_capture_on_commit_callbacks(execute=True):
        broken.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", down)
        host_client.post(url(event), {"action": "registered", "person": retry.pk})
    assert state(retry) == State.REGISTERED
    assert 'value="resend"' in host_client.get(url(event)).content.decode()
    with django_capture_on_commit_callbacks(execute=True):
        for _click in range(2):
            host_client.post(url(event), {"action": "resend", "person": retry.pk})
    assert [m.to for m in mail.outbox] == [[address(retry)]]
    assert 'value="resend"' not in host_client.get(url(event)).content.decode()


def test_the_sidebar_links_the_page_for_the_organizers_only(event, host_client, client):
    def labels(caller):
        page = caller.get(url(event, "dashboard"))
        return [item["label"] for item in page.context["nav_people"]]

    assert "Registration" in labels(host_client)
    client.force_login(loc_member(event))
    loc = labels(client)
    assert "Volunteer applications" in loc and "Registration" not in loc
