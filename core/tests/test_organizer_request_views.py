"""Organizer requests: submit, list, approve, decline, and who may do each."""

import datetime
import re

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

    def test_submit_stores_request_and_notifies_region_admins(self, client, region, reviewer):
        other_admin = RegionAdminFactory().user
        requester = UserFactory(email="orga@example.test")
        client.force_login(requester)
        response = client.post(REQUEST_URL, _request_payload(region))
        assert response["Location"] == LIST_URL
        req = OrganizerRequest.objects.get()
        assert (req.requester, req.region, req.status) == (requester, region, "pending")
        assert list(PendingToast.objects.values_list("recipient", flat=True)) == [reviewer.pk]
        [message] = mail.outbox
        assert message.to == [reviewer.email]
        assert _review_url(req) in message.body
        assert other_admin.email not in message.to

    @pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin"])
    def test_time_zone_starts_on_the_site_time_zone(self, client, settings, zone):
        settings.TIME_ZONE = zone
        client.force_login(UserFactory())
        body = client.get(REQUEST_URL).content.decode()
        assert re.search(rf'type="radio" name="timezone" value="{zone}"[^>]*checked', body)
        assert not re.search(r'name="timezone" value="Africa/Abidjan"[^>]*checked', body)

    def test_fresh_form_sends_the_browser_zone_hooks(self, client, region):
        client.force_login(UserFactory())
        response = client.get(REQUEST_URL)
        body = response.content.decode()
        assert response.context["form"].timezone_aliases is not None
        assert 'id="timezone-aliases"' in body
        assert 'id="region-timezones"' in body
        assert "js/tournament_create.js" in body

    def test_re_render_keeps_the_posted_zone_and_skips_the_browser_default(self, client, region):
        client.force_login(UserFactory())
        response = client.post(
            REQUEST_URL, {**_request_payload(region), "name": "", "timezone": "Asia/Tokyo"}
        )
        body = response.content.decode()
        assert response.context["form"].timezone_aliases is None
        assert 'id="timezone-aliases"' not in body
        assert re.search(r'name="timezone" value="Asia/Tokyo"[^>]*checked', body)

    def test_region_and_time_zone_are_single_choice_picklists(self, client, region):
        client.force_login(UserFactory())
        body = client.get(REQUEST_URL).content.decode()
        assert "<select" not in body
        assert f'type="radio" name="region" value="{region}"' in body
        assert 'type="radio" name="timezone" value="Europe/Berlin"' in body
        assert 'name="region" value=""' not in body  # required: no "none" row

    def test_reviewer_toast_renders_as_info_not_error(self, client, region, reviewer):
        client.force_login(UserFactory(email="orga@example.test"))
        client.post(REQUEST_URL, _request_payload(region))
        client.force_login(reviewer)
        body = client.get(LIST_URL).content.decode()
        assert 'class="alert alert-info"' in body
        assert "orga@example.test asked to organize Hamburg Open." in body
        assert "alert-danger" not in body

    def test_region_without_admins_notifies_site_admins(self, client, region, admin_user):
        client.force_login(UserFactory())
        client.post(REQUEST_URL, _request_payload(region))
        assert PendingToast.objects.get().recipient == admin_user

    def test_mail_outage_still_records_the_request(self, client, region, reviewer, monkeypatch):
        def dead_send_mail(**_kwargs):
            raise OSError("simulated outage")

        monkeypatch.setattr("core.views.organizer_request.send_mail", dead_send_mail)
        client.force_login(UserFactory())
        assert client.post(REQUEST_URL, _request_payload(region)).status_code == 302
        assert OrganizerRequest.objects.count() == 1
        assert PendingToast.objects.count() == 1

    def test_taken_slug_is_a_form_error(self, client, region):
        TournamentFactory(slug="hamburg-open")
        client.force_login(UserFactory())
        response = client.post(REQUEST_URL, _request_payload(region))
        assert response.status_code == 200
        assert "slug" in response.context["form"].errors

    def test_second_pending_request_for_same_slug_is_a_form_error(self, client, region):
        user = UserFactory()
        OrganizerRequestFactory(requester=user, slug="hamburg-open")
        client.force_login(user)
        response = client.post(REQUEST_URL, _request_payload(region))
        assert response.status_code == 200
        assert "pending request" in str(response.context["form"].errors["slug"])

    def test_end_before_start_is_rejected(self, client, region):
        client.force_login(UserFactory())
        payload = _request_payload(region, end_date="2020-01-01")
        assert client.post(REQUEST_URL, payload).status_code == 200
        assert not OrganizerRequest.objects.exists()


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

    @pytest.mark.parametrize("who", ["requester", "viewer", "foreign_admin"])
    def test_only_reviewers_may_open_it(self, client, req, who):
        user = {
            "requester": req.requester,
            "viewer": UserFactory(),
            "foreign_admin": RegionAdminFactory().user,
        }[who]
        client.force_login(user)
        assert client.get(_review_url(req)).status_code == 404
        assert client.post(_review_url(req), _approve_payload(req)).status_code == 404

    def test_site_admin_may_review_any_region(self, admin_client, req):
        assert admin_client.get(_review_url(req)).status_code == 200

    def test_form_is_prefilled_from_the_request(self, client, req, reviewer):
        client.force_login(reviewer)
        response = client.get(_review_url(req))
        form = response.context["form"]
        assert form.initial["slug"] == req.slug
        assert form.initial["region"] == req.region
        assert b"Hi there" in response.content

    def test_approve_creates_tournament_with_requester_as_host(self, client, req, reviewer):
        client.force_login(reviewer)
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

    def test_approve_with_taken_slug_rerenders(self, client, req, reviewer):
        TournamentFactory(slug=req.slug)
        client.force_login(reviewer)
        response = client.post(_review_url(req), _approve_payload(req))
        assert response.status_code == 200
        assert "slug" in response.context["form"].errors
        req.refresh_from_db()
        assert req.status == "pending"

    def test_decline_closes_without_creating(self, client, req, reviewer):
        client.force_login(reviewer)
        response = client.post(_review_url(req), {"decline": ""})
        assert response["Location"] == LIST_URL
        req.refresh_from_db()
        assert (req.status, req.decided_by, req.tournament) == ("declined", reviewer, None)
        assert not Tournament.objects.exists()
        assert PendingToast.objects.get(recipient=req.requester).level == "warning"

    def test_decided_request_cannot_be_decided_again(self, client, req, reviewer):
        client.force_login(reviewer)
        client.post(_review_url(req), {"decline": ""})
        assert client.post(_review_url(req), _approve_payload(req)).status_code == 404
        assert not Tournament.objects.exists()


class TestHome:
    def test_non_admin_gets_request_button(self, client):
        client.force_login(UserFactory())
        assert REQUEST_URL.encode() in client.get("/").content

    def test_region_admin_sees_pending_review_count(self, client, region, reviewer):
        OrganizerRequestFactory.create_batch(2, region=region)
        client.force_login(reviewer)
        assert b"2 tournament requests awaiting your review" in client.get("/").content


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
