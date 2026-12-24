"""The volunteer page (``/t/<slug>/volunteer/``) once the application is sent: changing it while it
waits, what the organizers see of the change, the sections and their old addresses."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Enquiry, JoinLink
from core.people.accommodation import offered_nights, request_of
from core.people.accommodation_models import AccommodationBlock
from core.people.models import Person
from core.tests.factories import RoleFactory, make_applicant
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

    host_client = signed_in(host)
    for page in (_url(tour, "applications"), _url(tour, "person_edit", pk=person.pk)):
        html = host_client.get(page).content.decode()
        assert "T-shirt" in html.split("data-changed>")[1].split("</")[0], page


def test_a_second_click_on_send_leaves_one_application_without_a_change(
    client, volunteer, tour, runner
):
    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    for _ in range(2):
        response = client.post(volunteer_url(tour), sent(runner, token=token))
        assert (response.status_code, response.url) == (302, volunteer_url(tour))
    assert Person.objects.get(tournament=tour).application_changed_at is None


def test_the_old_addresses_lead_to_their_sections(client, volunteer, tour):
    make_applicant(tournament=tour, user=volunteer, status="approved")
    for section in ("checklist", "accommodation", "retract"):
        response = client.get(_url(tour, f"volunteer_{section}"))
        assert response.url == f"{volunteer_url(tour)}#{section}"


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
