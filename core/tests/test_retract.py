"""A volunteer asks to retract their application (``core.people.retract``): nothing is deleted,
the request (with its reason) waits for the organizers, who are told, and the volunteer can
cancel it meanwhile. Only an application that may go can be retracted."""

import time
import types

import django_ratelimit.core
import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import ApplicationMarker, PendingToast
from core.people.applications import record_application
from core.people.models import Person, RoleAssignment
from core.people.retract import RetractRefused, request_retraction
from core.tests.factories import UserFactory, make_applicant
from core.tests.person_page_helpers import person_url
from core.tests.retract_helpers import make_volunteer, signed_in, soccer_match
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from soccer.models import Match, Referee
from tests.helpers import decide_data, give_permission, make_caller

pytestmark = pytest.mark.django_db

NOTICE = "the organizers of this tournament keep your name, e-mail, the date and the reason"


@pytest.fixture
def _freeze_ratelimit_window(monkeypatch):
    """Keep every request in one rate-limit window (as in test_volunteer_form)."""
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))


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


def test_a_volunteers_request_waits_for_the_organizers_and_can_be_cancelled(tour, volunteer, me):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    assert "Retract application</a>" in _page(me, tour).content.decode()
    form = me.get(_url(tour))
    assert form.status_code == 200 and NOTICE in _html(form)

    # a reason longer than a note is refused once
    response = me.post(_url(tour), {"reason": "x" * 1001})
    assert response.status_code == 200
    assert len(response.context["form"].errors["reason"]) == 1
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None

    # the request deletes nothing and is told once, without the reason, to the organizers and the
    # committees of the roles
    soccer_chair = make_caller("soccer.committee", tour)
    rescue_chair = make_caller("rescue.committee", tour)
    onstage_chair = make_caller("onstage.committee", tour)
    host_user = make_caller("host", tour)
    give_permission(host_user, tour, "soccer.committee")  # a host on a committee: one toast still
    assert me.post(_url(tour), {"reason": "Exams moved."}).status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is not None
    assert volunteer.retraction_reason == "Exams moved."
    assert Referee.objects.filter(person=volunteer).exists()
    assert RoleAssignment.objects.filter(person=volunteer).exists()
    assert not ApplicationMarker.objects.exists()
    page = _page(me, tour).content.decode()
    assert "to retract your application. They delete it" in page
    assert "Cancel the request" in page and "Retract application</a>" not in page
    toasts = list(PendingToast.objects.filter(text__contains="asked to retract their application"))
    told = [toast.recipient_id for toast in toasts]
    # A referee: the organizers and the Soccer committee hear it; a Rescue judge's committee too.
    assert {host_user.pk, soccer_chair.pk, rescue_chair.pk} <= set(told)
    assert len(told) == len(set(told))
    assert onstage_chair.pk not in told and volunteer.user_id not in told
    assert not PendingToast.objects.filter(text__contains="Exams moved").exists()
    assert all("See their page" in toast.text for toast in toasts)

    # only organizers read the reason
    approved = reverse("tournament:applications_approved", kwargs={"slug": tour.slug})
    host = signed_in(host_user)
    chair = signed_in(soccer_chair)
    for client, reads in ((host, True), (chair, False)):
        page = client.get(person_url(tour, volunteer)).content.decode()
        listed = client.get(approved).content.decode()
        assert "to retract their application" in page and "Asked to retract" in listed
        assert ("Exams moved." in page) is reads and ("Exams moved." in listed) is reads
        assert ("Delete it on their page" in listed) is reads

    # the reason stands on its own line in the banner; one ending in a period gets no second one
    page = host.get(person_url(tour, volunteer)).content.decode()
    assert "<div data-retraction-reason>Their reason: &ldquo;Exams moved.&rdquo;</div>" in page
    assert "&rdquo;." not in page and "&rdquo; Only organizers" not in page
    ApplicationMarker.objects.create(
        tournament=tour,
        first_name="Ada",
        last_name="Lovelace",
        email=volunteer.email.lower(),
        reason="Never came to the venue.",
    )
    page = host.get(person_url(tour, volunteer)).content.decode()
    assert "Exams moved.&rdquo;" in page and "venue.&rdquo;" in page
    assert "&rdquo;." not in page

    # an approved person's request survives a re-application
    record_application(
        tour, volunteer.user, first_name=volunteer.first_name, last_name=volunteer.last_name
    )
    volunteer.refresh_from_db()
    assert volunteer.status == Person.Status.APPROVED
    assert volunteer.retraction_requested_at is not None
    assert volunteer.retraction_reason == "Exams moved."

    # the volunteer cancels; a request needs no reason; a reason without a period is quoted too
    response = me.post(_url(tour), {"cancel": "1"})
    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None and volunteer.retraction_reason == ""
    assert "Retract application</a>" in _page(me, tour).content.decode()
    assert me.post(_url(tour), {"reason": ""}).status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is not None and volunteer.retraction_reason == ""
    me.post(_url(tour), {"cancel": "1"})
    me.post(_url(tour), {"reason": "Exams moved"})
    page = host.get(person_url(tour, volunteer)).content.decode()
    assert "<div data-retraction-reason>Their reason: &ldquo;Exams moved&rdquo;</div>" in page


def test_only_an_application_that_may_go_can_be_retracted(tour, volunteer, me):
    # a decline drops a pending request
    """One shared world for several facets of one scenario; a world costs more than a check."""
    person = make_applicant(tournament=tour, user=UserFactory(), league_type="soccer")
    person.retraction_requested_at, person.retraction_reason = timezone.now(), "Exams."
    person.save()
    host = signed_in(make_caller("host", tour))
    decide = reverse("tournament:application_decide", kwargs={"slug": tour.slug, "pk": person.pk})
    assert host.post(decide, decide_data(person, "decline")).status_code == 302
    person.refresh_from_db()
    assert person.status == Person.Status.DECLINED
    assert person.retraction_requested_at is None and person.retraction_reason == ""
    declined = reverse("tournament:applications_declined", kwargs={"slug": tour.slug})
    listed = host.get(declined).content.decode()
    assert person.last_name in listed and "Asked to retract" not in listed

    # a declined person cannot retract
    client = signed_in(person.user)
    assert "Retract application</a>" not in _page(client, tour).content.decode()
    assert client.post(_url(tour), {"reason": ""}).status_code == 302
    person.refresh_from_db()
    assert person.retraction_requested_at is None
    with pytest.raises(RetractRefused):
        request_retraction(person, "")

    # a person without an application has nothing to retract, and the form says what is kept
    newcomer = UserFactory()
    stranger = signed_in(newcomer)
    assert NOTICE in _html(_page(stranger, tour))
    assert stranger.post(_url(tour), {"reason": ""}).status_code == 302
    assert not Person.objects.filter(tournament=tour, user=newcomer).exists()

    # recorded work hides the button and the server refuses
    soccer_match(tour, volunteer.referee, status=Match.Status.COMPLETED)
    html = _html(_page(me, tour))
    assert "You've already helped at this tournament" in html
    assert "Retract application</a>" not in html
    assert me.post(_url(tour), {"reason": ""}).status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None
    with pytest.raises(RetractRefused):
        request_retraction(volunteer, "")

    # an archived tournament refuses
    tour.is_archived = True
    tour.save(update_fields=["is_archived"])
    assert me.post(_url(tour), {"reason": ""}).status_code in (403, 404, 423)
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None


@pytest.mark.usefixtures("_freeze_ratelimit_window")
def test_requests_share_the_application_forms_rate_limit_and_cancel_never_counts(
    tour, volunteer, me
):
    for _ in range(10):  # the first one asks; the rest find it pending and change nothing
        assert me.post(_url(tour), {"reason": "Exams."}).status_code == 302
    assert me.post(_url(tour), {"reason": "Exams."}).status_code == 429

    # The budget is used up, and the pending request can still be taken back.
    response = me.post(_url(tour), {"cancel": "1"})
    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None
    # A new request is still refused until the hour is over; other volunteers are not affected.
    assert me.post(_url(tour), {"reason": ""}).status_code == 429
    volunteer.refresh_from_db()
    assert volunteer.retraction_requested_at is None
    assert signed_in(UserFactory()).post(_url(tour), {"reason": ""}).status_code == 302
