"""Organizer requests: submit, list, approve, decline, and who may do each."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse

from core.models import OrganizerRequest, PendingToast, Tournament, TournamentMembership
from core.tests.factories import (
    OrganizerRequestFactory,
    RegionAdminFactory,
    TournamentFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

REQUEST_URL = reverse("core:organizer_request_create")
LIST_URL = reverse("core:organizer_request_list")


def _review_url(req):
    return reverse("core:organizer_request_review", kwargs={"pk": req.pk})


def _request_payload(region, **overrides):
    start = datetime.date.today() + datetime.timedelta(days=90)
    return {
        "region": region,
        "name": "Hamburg Open",
        "slug": "hamburg-open",
        "start_date": start.isoformat(),
        "end_date": (start + datetime.timedelta(days=1)).isoformat(),
        "timezone": "Europe/Berlin",
        "description": "",
        "message": "We have a gym for two days.",
        **overrides,
    }


def _approve_payload(req, **overrides):
    return {
        "name": req.name,
        "slug": req.slug,
        "region": req.region,
        "start_date": req.start_date.isoformat(),
        "end_date": req.end_date.isoformat(),
        "timezone": req.timezone,
        "description": req.description,
        "approve": "",
        **overrides,
    }


@pytest.fixture
def region():
    return "germany"


@pytest.fixture
def reviewer(region):
    return RegionAdminFactory(region=region).user


class TestSubmit:
    def test_region_admin_is_sent_to_the_create_form(self, client, reviewer):
        client.force_login(reviewer)
        assert client.get(REQUEST_URL)["Location"] == reverse("core:tournament_create")

    def test_non_admin_create_url_redirects_to_request(self, client):
        client.force_login(UserFactory())
        assert client.get(reverse("core:tournament_create"))["Location"] == REQUEST_URL

    def test_mail_outage_still_records_the_request(self, client, region, reviewer, monkeypatch):
        def dead_send_mail(**_kwargs):
            raise OSError("simulated outage")

        monkeypatch.setattr("core.views.organizer_request.send_mail", dead_send_mail)
        client.force_login(UserFactory())
        assert client.post(REQUEST_URL, _request_payload(region)).status_code == 302
        assert OrganizerRequest.objects.count() == 1
        assert PendingToast.objects.count() == 1

    def test_a_taken_slug_a_second_pending_request_and_a_backwards_date_are_form_errors(
        self, client, region
    ):
        TournamentFactory(slug="hamburg-open")
        user = UserFactory()
        client.force_login(user)
        response = client.post(REQUEST_URL, _request_payload(region))
        assert response.status_code == 200
        assert "slug" in response.context["form"].errors
        payload = _request_payload(region, end_date="2020-01-01")
        assert client.post(REQUEST_URL, payload).status_code == 200
        assert not OrganizerRequest.objects.exists()
        OrganizerRequestFactory(requester=user, slug="second-cup")
        response = client.post(REQUEST_URL, _request_payload(region, slug="second-cup"))
        assert response.status_code == 200
        assert "pending request" in str(response.context["form"].errors["slug"])


class TestList:
    def test_shows_own_requests_and_reviewable_ones(self, client, region, reviewer):
        mine = OrganizerRequestFactory(requester=reviewer, name="My Own Cup")
        theirs = OrganizerRequestFactory(region=region, name="Their Cup")
        foreign = OrganizerRequestFactory(name="Foreign Cup")
        client.force_login(reviewer)
        response = client.get(LIST_URL)
        assert list(response.context["to_review"]) == [theirs]
        assert list(response.context["mine"]) == [mine]
        assert foreign.name.encode() not in response.content


class TestReview:
    @pytest.fixture
    def req(self, region):
        return OrganizerRequestFactory(region=region, message="Hi there")

    def test_a_taken_slug_rerenders_then_approving_makes_the_requester_host_once(
        self, client, req, reviewer
    ):
        taken = TournamentFactory(slug=req.slug)
        client.force_login(reviewer)
        response = client.post(_review_url(req), _approve_payload(req))
        assert response.status_code == 200
        assert "slug" in response.context["form"].errors
        req.refresh_from_db()
        assert req.status == "pending"

        taken.delete()
        response = client.post(_review_url(req), _approve_payload(req, name="Renamed Cup"))
        tournament = Tournament.objects.get(slug=req.slug)
        assert response["Location"] == reverse("tournament:dashboard", kwargs={"slug": req.slug})
        assert tournament.name == "Renamed Cup"
        assert TournamentMembership.objects.filter(
            user=req.requester, tournament=tournament, role="host"
        ).exists()
        assert not TournamentMembership.objects.filter(user=reviewer).exists()
        req.refresh_from_db()
        assert (req.status, req.decided_by, req.tournament) == ("approved", reviewer, tournament)
        assert req.decided_at is not None
        assert PendingToast.objects.get(recipient=req.requester).level == "success"
        assert mail.outbox[-1].to == [req.requester.email]
        # A decided request cannot be decided again.
        assert client.post(_review_url(req), _approve_payload(req)).status_code == 404
        assert Tournament.objects.count() == 1

    def test_decline_closes_without_creating(self, client, req, reviewer):
        client.force_login(reviewer)
        response = client.post(_review_url(req), {"decline": ""})
        assert response["Location"] == LIST_URL
        req.refresh_from_db()
        assert (req.status, req.decided_by, req.tournament) == ("declined", reviewer, None)
        assert not Tournament.objects.exists()
        assert PendingToast.objects.get(recipient=req.requester).level == "warning"


def test_a_user_cannot_pile_up_pending_requests(client, region):
    # V5-25: each request toasts and mails every admin of the region.
    from core.views.organizer_request import MAX_PENDING_PER_USER

    user = UserFactory()
    client.force_login(user)
    for i in range(MAX_PENDING_PER_USER):
        OrganizerRequestFactory(requester=user, region=region, slug=f"open-{i}")
    mail.outbox.clear()
    response = client.post(REQUEST_URL, _request_payload(region, slug="one-too-many"))
    assert response.status_code == 200  # the form again, with the reason
    assert not OrganizerRequest.objects.filter(slug="one-too-many").exists()
    assert mail.outbox == []
