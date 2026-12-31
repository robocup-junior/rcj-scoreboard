"""A volunteer asks to retract their application (``core.people.retract``): nothing is deleted,
the request (with its reason) waits for the organizers, who are told, and the volunteer can
cancel it meanwhile. Only an application that may go can be retracted."""

import time
import types

import django_ratelimit.core
import pytest
from django.urls import reverse
from django.utils import timezone

from core.people.models import Person
from core.people.retract import RetractRefused, request_retraction
from core.tests.factories import UserFactory, make_applicant
from core.tests.retract_helpers import make_volunteer, signed_in, soccer_match
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import with_profile
from soccer.models import Match
from tests.helpers import decide_data, make_caller

pytestmark = pytest.mark.django_db

NOTICE = "the organizers of this tournament keep your name, email, the date and the reason"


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
    assert "Retract application</button>" not in _page(client, tour).content.decode()
    assert client.post(_url(tour), {"reason": ""}).status_code == 302
    person.refresh_from_db()
    assert person.retraction_requested_at is None
    with pytest.raises(RetractRefused):
        request_retraction(person, "")

    # a person without an application has nothing to retract, and the form says what is kept
    newcomer = with_profile(UserFactory())
    stranger = signed_in(newcomer)
    assert NOTICE in _html(_page(stranger, tour))
    assert stranger.post(_url(tour), {"reason": ""}).status_code == 302
    assert not Person.objects.filter(tournament=tour, user=newcomer).exists()

    # recorded work hides the button and the server refuses
    soccer_match(tour, volunteer.referee, status=Match.Status.COMPLETED)
    html = _html(_page(me, tour))
    assert "You've already helped at this tournament" in html
    assert "Retract application</button>" not in html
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
