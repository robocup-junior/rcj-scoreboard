"""A volunteer asks to retract their application (``core.people.retract``): nothing is deleted,
the request (with its reason) waits for the organizers, who are told, and the volunteer can
cancel it meanwhile. Only an application that may go can be retracted."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import ApplicationMarker, PendingToast
from core.people.models import Person, RoleAssignment
from core.people.retract import RetractRefused, request_retraction
from core.tests.factories import PersonFactory, UserFactory
from core.tests.person_page_helpers import person_url
from core.tests.retract_helpers import make_volunteer, signed_in, soccer_match
from soccer.models import Match, Referee
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

NOTICE = "the organizers of this tournament keep your name, e-mail, the date and the reason"


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def volunteer(tour):
    return make_volunteer(tour)


@pytest.fixture
def me(volunteer):
    return signed_in(volunteer.user)


def _url(tour):
    return reverse("tournament:volunteer_retract", kwargs={"slug": tour.slug})


def _page(client, tour):
    return client.get(reverse("tournament:volunteer_form", kwargs={"slug": tour.slug}))


def _html(response) -> str:
    return response.content.decode().replace("&#x27;", "'")


@pytest.mark.parametrize("reason", ["", "I broke my leg."])
def test_a_request_deletes_nothing_and_waits_for_the_organizers(tour, volunteer, me, reason):
    assert "Retract application</a>" in _page(me, tour).content.decode()
    form = me.get(_url(tour))
    assert form.status_code == 200 and NOTICE in _html(form)

    response = me.post(_url(tour), {"reason": reason})

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is not None
    assert volunteer.retraction_reason == reason
    assert Referee.objects.filter(person=volunteer).exists()
    assert RoleAssignment.objects.filter(person=volunteer).exists()
    assert not ApplicationMarker.objects.exists()
    page = _page(me, tour).content.decode()
    assert "to retract your application. They delete it" in page
    assert "Cancel the request" in page and "Retract application</a>" not in page


def test_a_reason_longer_than_a_note_is_refused(tour, volunteer, me):
    response = me.post(_url(tour), {"reason": "x" * 1001})
    assert response.status_code == 200
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None


def test_the_request_is_told_to_the_organizers_and_committees_with_the_reason(tour, volunteer, me):
    soccer_chair = make_caller("soccer.committee", tour)
    rescue_chair = make_caller("rescue.committee", tour)
    onstage_chair = make_caller("onstage.committee", tour)
    host = make_caller("host", tour)
    me.post(_url(tour), {"reason": "Exams moved."})

    toasts = PendingToast.objects.filter(text__contains="asked to retract their application")
    told = {toast.recipient_id for toast in toasts}
    # A referee: the organizers and the Soccer committee hear it; a Rescue judge's committee too.
    assert {host.pk, soccer_chair.pk, rescue_chair.pk} <= told
    assert onstage_chair.pk not in told and volunteer.user_id not in told
    assert all("Reason: Exams moved." in toast.text for toast in toasts)

    page = signed_in(host).get(person_url(tour, volunteer)).content.decode()
    assert "to retract their application" in page and "Exams moved." in page
    listed = signed_in(host).get(
        reverse("tournament:applications_approved", kwargs={"slug": tour.slug})
    )
    assert "Asked to retract" in listed.content.decode()


def test_the_volunteer_cancels_a_pending_request(tour, volunteer, me):
    me.post(_url(tour), {"reason": "Maybe not."})
    response = me.post(_url(tour), {"cancel": "1"})

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None
    assert volunteer.retraction_reason == ""
    assert "Retract application</a>" in _page(me, tour).content.decode()


def test_recorded_work_hides_the_button_and_the_server_refuses(tour, volunteer, me):
    soccer_match(tour, volunteer.referee, status=Match.Status.COMPLETED)

    html = _html(_page(me, tour))
    assert "You've already helped at this tournament" in html
    assert "Retract application</a>" not in html
    assert me.post(_url(tour), {"reason": ""}).status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None
    with pytest.raises(RetractRefused):
        request_retraction(volunteer, "")


def test_a_declined_person_cannot_retract(tour):
    person = PersonFactory(
        tournament=tour,
        user=UserFactory(),
        status=Person.Status.DECLINED,
        applied_at=timezone.now(),
    )
    client = signed_in(person.user)

    assert "Retract application</a>" not in _page(client, tour).content.decode()
    assert client.post(_url(tour), {"reason": ""}).status_code == 302
    person.refresh_from_db()
    assert person.retraction_requested_at is None
    with pytest.raises(RetractRefused):
        request_retraction(person, "")


def test_a_person_without_an_application_has_nothing_to_retract(tour):
    client = signed_in(UserFactory())
    assert client.post(_url(tour), {"reason": ""}).status_code == 302
    assert not Person.objects.filter(tournament=tour).exists()


def test_an_archived_tournament_refuses(tour, volunteer, me):
    tour.is_archived = True
    tour.save(update_fields=["is_archived"])
    assert me.post(_url(tour), {"reason": ""}).status_code in (403, 404, 423)
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None


def test_the_application_form_says_what_is_kept(tour):
    client = signed_in(UserFactory())
    assert NOTICE in _html(_page(client, tour))
