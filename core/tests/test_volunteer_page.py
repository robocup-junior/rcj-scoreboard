"""The volunteer page (``/t/<slug>/volunteer/``) once the application is sent: changing it while it
waits, what the organizers see of the change, the sections and their old addresses."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.enquiries.models import EnquiryMessage
from core.enquiries.questions import earlier_questions
from core.models import Enquiry, JoinLink, PendingToast
from core.people.accommodation import offered_nights, request_of
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.approval import A, decide, expire_holds, plan
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person
from core.people.service import referee_role
from core.tests.factories import LeagueFactory, RoleFactory, make_applicant
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import sent, volunteer_url
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def runner(tour):
    return RoleFactory(tournament=tour, name="Runner")


def _url(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _change(client, tour, *roles, **answers):
    """Send the page again as it is shown, with ``answers`` changed."""
    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    return client.post(volunteer_url(tour), sent(*roles, token=token, **answers))


def test_a_waiting_application_can_be_changed_and_keeps_its_place(
    client, volunteer, tour, runner, host
):
    link = JoinLink.objects.create(tournament=tour, label="Runners", code="RUNNERS2")
    first = timezone.now() - datetime.timedelta(days=3)
    _change(client, tour, runner)
    person = Person.objects.get()
    person.applied_at, person.join_link = first, link
    person.save()

    # Sent again as it is: nothing changed, so there is nothing to tell.
    assert _change(client, tour, runner).status_code == 302
    person.refresh_from_db()
    assert (person.application_changed_at, person.application_changed_parts) == (None, [])

    response = _change(client, tour, runner, tshirt_size="l", application_note="Vegan")
    assert response.url == volunteer_url(tour)
    person.refresh_from_db()
    assert (person.status, person.applied_at, person.join_link) == (
        Person.Status.APPLIED,
        first,
        link,
    )
    assert person.application_changed_at is not None

    tour.timezone = "Asia/Tokyo"
    tour.save()
    host_client = signed_in(host)
    for page in (_url(tour, "applications"), _url(tour, "person_edit", pk=person.pk)):
        html = host_client.get(page).content.decode()
        line = html.split("data-changed>")[1].split("</")[0]
        assert "T-shirt" in line and " JST" in line, page


@pytest.mark.parametrize("offer", [True, False])
def test_the_leagues_picked_through_a_join_link_survive_a_save(
    client, volunteer, tour, runner, offer
):
    leagues = [LeagueFactory(tournament=tour, name=name) for name in ("Line", "Maze")]
    person = make_applicant(tournament=tour, user=volunteer, leagues=leagues, referee=offer)
    person.join_link = JoinLink.objects.create(tournament=tour, label="Link", code="LEAGUES2")
    person.save()
    before = person.preferred_roles
    shown = [referee_role(tour)] if offer else []
    card = {"leagues": [league.pk for league in leagues]} if offer else {}

    assert _change(client, tour, *shown, application_note="Hi", **card).status_code == 302
    person.refresh_from_db()
    assert person.preferred_roles == before
    assert "note" in person.application_changed_parts
    assert "wishes" not in person.application_changed_parts

    # A role added counts, and a Referee pick taken out takes its leagues with it.
    assert _change(client, tour, runner, application_note="Hi").status_code == 302
    person.refresh_from_db()
    names = [(wish["rank"], wish["role_name"], wish["league"]) for wish in person.preferred_roles]
    kept = [] if offer else [(2, "Volunteer", "Line"), (3, "Volunteer", "Maze")]
    assert names == [(1, "Runner", None), *kept]


@pytest.mark.parametrize("changed", [{"tshirt_size": "l"}, {"arrival_unknown": "on"}])
def test_a_change_during_the_hold_waits_for_a_new_decision(
    client, volunteer, tour, runner, host, changed
):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    _change(client, tour, runner)
    person = Person.objects.get()
    ran_out = timezone.now() - datetime.timedelta(minutes=1)
    hold = plan(
        person,
        A.APPROVE,
        mode=tour.approval_mode,
        sides=frozenset({Side.LOCAL}),
        now=ran_out,
        hold_hours=0,
    )
    decide(person, hold, actor=host, roles=[runner])

    # Sent again as it is: the approval still fits what they sent.
    _change(client, tour, runner)
    person.refresh_from_db()
    assert (person.status, person.hold_until) == (Person.Status.HELD, ran_out)

    _change(client, tour, runner, **changed)
    person.refresh_from_db()
    assert (person.status, person.held_side, person.hold_until) == (
        Person.Status.APPLIED,
        "",
        None,
    )
    assert person.application_decisions.last().action == A.CHANGED
    assert PendingToast.objects.filter(recipient=host, text__contains="changed").count() == 1
    assert expire_holds(tour, timezone.now()) == []


def test_a_second_click_on_send_leaves_one_application_without_a_change(
    client, volunteer, tour, runner
):
    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    for _ in range(2):
        response = client.post(volunteer_url(tour), sent(runner, token=token))
        assert (response.status_code, response.url) == (302, volunteer_url(tour))
    assert Person.objects.get(tournament=tour).application_changed_at is None


def test_a_second_click_on_send_changes_says_they_are_saved(client, volunteer, tour, runner):
    make_applicant(tournament=tour, user=volunteer, status="applied")
    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    changes = sent(runner, token=token, application_note="Hi")
    assert client.post(volunteer_url(tour), changes).status_code == 302
    first = Person.objects.get().application_changed_at

    again = client.post(volunteer_url(tour), changes, follow=True)
    assert "Your changes are saved." in again.content.decode()
    assert Person.objects.get().application_changed_at == first
    other = client.post(volunteer_url(tour), {**changes, "application_note": "Bye"})
    assert other.status_code == 409
    assert Person.objects.get().application_note == "Hi"


def test_someone_never_asked_about_the_journey_gets_no_answer_from_a_save(
    client, volunteer, tour, runner
):
    tour.accommodation_enabled = True
    tour.save()
    new = client.get(volunteer_url(tour)).context["form"]
    assert new["arrival_unknown"].value() is True
    person = make_applicant(tournament=tour, user=volunteer, status="applied")
    waiting = client.get(volunteer_url(tour)).context["form"]
    person.status = Person.Status.APPROVED
    person.save()
    accepted = client.get(volunteer_url(tour)).context["bed_section"]["form"]
    for form in (waiting, accepted):
        assert not form["arrival_unknown"].value() and not form["departure_unknown"].value()


def test_a_page_from_before_a_withdrawal_on_your_data_does_not_undo_it(
    client, volunteer, tour, runner
):
    _change(client, tour, runner, retain_data="on")
    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    client.post(_url(tour, "volunteer_data"), {})
    assert Person.objects.get().retain_data_at is None

    stale = client.post(
        volunteer_url(tour), sent(runner, token=token, retain_data="on", tshirt_size="l")
    )
    assert stale.status_code == 409
    assert Person.objects.get().retain_data_at is None


def test_the_old_addresses_lead_to_their_sections(client, volunteer, tour):
    make_applicant(tournament=tour, user=volunteer, status="approved")
    for section in ("checklist", "accommodation", "retract"):
        response = client.get(_url(tour, f"volunteer_{section}"))
        assert response.url == f"{volunteer_url(tour)}#{section}"


def test_a_stay_can_be_read_but_not_changed_after_the_archive(client, volunteer, tour):
    tour.accommodation_enabled = True
    tour.save()
    person = make_applicant(tournament=tour, user=volunteer, status="approved", referee=False)
    night = offered_nights(tour)[0]
    AccommodationRequest.objects.create(
        person=person, nights=[night.key], confirmed_nights=[night.key], state="confirmed"
    )
    tour.is_archived = True
    tour.save()

    url = _url(tour, "volunteer_accommodation")
    page = client.get(url, follow=True)
    html = page.content.decode()
    assert page.status_code == 200
    assert 'id="accommodation"' in html and night.label in html
    assert 'name="need_bed"' not in html and 'name="application_note"' not in html

    assert client.post(url, {}).status_code == 423
    client.post(volunteer_url(tour), {"application_note": "Changed"})
    person = Person.objects.get()
    assert (request_of(person).nights, person.application_note) == ([night.key], "")


def test_a_section_with_something_to_do_or_an_error_starts_open(client, volunteer, tour, runner):
    make_applicant(tournament=tour, user=volunteer, status="applied", tshirt_size="")
    opened = client.get(volunteer_url(tour)).context["open_sections"]
    assert "tshirt" in opened and "about-you" not in opened and "retract" not in opened

    refused = _change(client, tour, runner, tshirt_size="l", first_name="")
    assert "about-you" in refused.context["open_sections"]


def test_your_questions_say_whether_they_were_answered(client, volunteer, tour):
    make_applicant(tournament=tour, user=volunteer, status="applied")
    client.post(
        reverse("core:contact"),
        {"tournament": tour.slug, "category": "general", "message": "Is there parking?"},
    )
    enquiry = Enquiry.objects.get()
    page = client.get(volunteer_url(tour))
    assert "Is there parking?" in page.content.decode()
    assert "Waiting for an answer" in page.content.decode()
    assert f'id="question-{enquiry.pk}"' in client.get(reverse("core:contact")).content.decode()

    # Closed by the organizers without a reply, then with one.
    enquiry.status = Enquiry.Status.CLOSED
    enquiry.save()
    assert [row["status"] for row in earlier_questions(volunteer, tour)] == ["Closed"]
    enquiry.messages.create(kind=EnquiryMessage.Kind.REPLY, body="Yes.")
    assert [row["status"] for row in earlier_questions(volunteer, tour)] == ["Answered"]


def test_the_accommodation_section_records_its_changes_and_refuses_a_stale_page(
    client, volunteer, tour
):
    tour.accommodation_enabled = True
    tour.save()
    AccommodationBlock.objects.create(tournament=tour, name="Everyone", beds=5, is_default=True)
    person = make_applicant(tournament=tour, user=volunteer, status="approved")
    url = _url(tour, "volunteer_accommodation")
    token = client.get(volunteer_url(tour)).context["bed_section"]["form"]["bed_token"].value()
    first, second = (offered_nights(tour)[i].key for i in (0, 1))
    data = {"need_bed": "on", "bed_token": token, "arrival_at": f"{first}T10:00"}

    assert client.post(url, data | {"nights": [first]}).status_code == 302
    person.refresh_from_db()
    assert person.application_changed_parts == ["bed", "travel"]

    stale = client.post(url, data | {"nights": [second], "arrival_at": f"{first}T12:00"})
    assert stale.status_code == 409
    assert "data-stale-reload" in stale.content.decode()
    form = stale.context["bed_section"]["form"]
    assert (form["nights"].value(), form["bed_token"].value()) == ([second], token)
    arrival = person.arrival_at
    person = Person.objects.get(pk=person.pk)
    assert (person.arrival_at, request_of(person).nights) == (arrival, [first])


@pytest.mark.parametrize("how", ["closed", "slot manager", "private"])
def test_an_accepted_volunteer_keeps_their_page_when_applications_stop(
    client, volunteer, tour, how
):
    tour.accommodation_enabled = True
    if how == "closed":
        tour.accept_volunteer_requests = False
    elif how == "slot manager":
        tour.people_source = "slot_manager"
    else:
        tour.is_public = False
    tour.save()
    AccommodationBlock.objects.create(tournament=tour, name="Everyone", beds=5, is_default=True)
    person = make_applicant(tournament=tour, user=volunteer, status="approved")

    page = client.get(volunteer_url(tour))
    assert page.status_code == 200
    html = page.content.decode()
    for section in ("checklist", "accommodation", "questions", "retract"):
        assert f'id="{section}"' in html, section

    accommodation = _url(tour, "volunteer_accommodation")
    refused = client.post(accommodation, {"need_bed": "on", "arrival_unknown": "on"})
    assert "nights" in refused.context["bed_section"]["form"].errors
    assert "accommodation" in refused.context["open_sections"]
    night = offered_nights(tour)[0].key
    assert client.post(accommodation, {"need_bed": "on", "nights": [night]}).status_code == 302
    assert request_of(Person.objects.get(pk=person.pk)).nights == [night]
