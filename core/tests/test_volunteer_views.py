"""Volunteer requests: the public request page and its status."""

import time
import types
from urllib.parse import quote

import django_ratelimit.core
import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.models import PendingToast, VolunteerRequest
from core.tests.factories import (
    LeagueFactory,
    TournamentMembershipFactory,
    UserFactory,
    VolunteerRequestFactory,
)
from core.views.volunteer import VolunteerRequestView
from soccer.tests.factories import RefereeFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_ratelimit_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def _freeze_ratelimit_window(monkeypatch):
    """Keep every request in one epoch-aligned rate-limit window (see test_auth_views)."""
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))


@pytest.fixture
def volunteer(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


def _url(tournament):
    return reverse("tournament:volunteer_request", kwargs={"slug": tournament.slug})


def _my_matches(tournament):
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


def _payload(**overrides):
    return {"first_name": "Grace", "last_name": "Hopper", "note": "", **overrides}


class TestAccess:
    def test_public_tournament(self, client_for, public_tournament):
        assert_access(
            client_for,
            _url(public_tournament),
            anon="login",
            viewer=200,
            referee=200,
            editor=200,
            host=200,
            region_admin=200,
        )

    def test_anonymous_callers_log_in_first_with_next(self, client, public_tournament):
        url = _url(public_tournament)
        response = client.get(url)
        assert response["Location"] == f"{reverse('accounts:login')}?next={quote(url)}"

    def test_private_tournament_is_hidden_and_closed(self, client_for, tournament):
        # Outsiders cannot tell it exists; members see that requests are closed.
        assert_access(client_for, _url(tournament), anon=404, viewer=404, referee=404, host=404)
        response = client_for("referee").get(_url(tournament))
        assert b"not taking volunteer requests" in response.content

    @pytest.mark.parametrize("state", ["setting_off", "archived"])
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_closed(self, client, volunteer, public_tournament, state, method):
        if state == "setting_off":
            public_tournament.accept_volunteer_requests = False
        else:
            public_tournament.is_archived = True
        public_tournament.save()
        response = getattr(client, method)(_url(public_tournament), _payload())
        assert response.status_code == 404
        assert b"not taking volunteer requests" in response.content
        assert b'name="first_name"' not in response.content
        assert not VolunteerRequest.objects.exists()

    def test_missing_tournament_404s(self, client, volunteer):
        url = reverse("tournament:volunteer_request", kwargs={"slug": "nope"})
        assert client.get(url).status_code == 404


class TestForm:
    def test_prefills_names_and_lists_the_leagues(self, client, volunteer, public_tournament):
        LeagueFactory(tournament=public_tournament, abbrev="IR", name="Infrared")
        response = client.get(_url(public_tournament))
        html = response.content.decode()
        assert 'value="Grace"' in html and 'value="Hopper"' in html
        assert "Infrared" in html
        assert response.context["form"].fields["leagues"].label == "Preferred leagues"
        assert 'name="note"' in html

    def test_submit_stores_the_request_and_toasts_the_hosts(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        LeagueFactory(tournament=public_tournament, abbrev="VIS")
        host = TournamentMembershipFactory(tournament=public_tournament, role="host").user
        TournamentMembershipFactory(
            tournament=public_tournament, role="host", user=UserFactory(is_active=False)
        )
        TournamentMembershipFactory(tournament=public_tournament, role="editor")
        response = client.post(
            _url(public_tournament),
            _payload(first_name="Gracie", leagues=[ir.pk], note="Refereed at RoboCup 2025."),
        )
        assert response.status_code == 302
        assert response["Location"] == _url(public_tournament)
        req = VolunteerRequest.objects.get()
        assert (req.tournament, req.user, req.status) == (public_tournament, volunteer, "pending")
        assert (req.first_name, req.last_name) == ("Gracie", "Hopper")
        assert req.note == "Refereed at RoboCup 2025."
        assert list(req.leagues.all()) == [ir]
        toasts = PendingToast.objects.all()
        assert [t.recipient for t in toasts] == [host]
        assert toasts[0].text == f"Gracie Hopper asked to volunteer at {public_tournament.name}."
        # Asking makes nobody a referee or a member yet.
        assert not public_tournament.referees.exists()
        assert not public_tournament.memberships.filter(user=volunteer).exists()

    def test_a_requesting_host_gets_no_toast(self, client, volunteer, public_tournament):
        TournamentMembershipFactory(tournament=public_tournament, user=volunteer, role="host")
        client.post(_url(public_tournament), _payload())
        assert VolunteerRequest.objects.filter(user=volunteer).exists()
        assert not PendingToast.objects.exists()

    def test_leagues_are_required_when_the_tournament_has_any(
        self, client, volunteer, public_tournament
    ):
        LeagueFactory(tournament=public_tournament)
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 200
        assert "leagues" in response.context["form"].errors
        assert not VolunteerRequest.objects.exists()

    def test_no_league_field_without_leagues(self, client, volunteer, public_tournament):
        response = client.get(_url(public_tournament))
        assert "leagues" not in response.context["form"].fields
        client.post(_url(public_tournament), _payload())
        assert VolunteerRequest.objects.get().leagues.count() == 0

    def test_a_foreign_league_is_rejected(self, client, volunteer, public_tournament):
        LeagueFactory(tournament=public_tournament)
        response = client.post(_url(public_tournament), _payload(leagues=[LeagueFactory().pk]))
        assert "leagues" in response.context["form"].errors
        assert not VolunteerRequest.objects.exists()

    def test_the_note_is_capped(self, client, volunteer, public_tournament):
        response = client.post(_url(public_tournament), _payload(note="x" * 1001))
        assert "note" in response.context["form"].errors
        assert not VolunteerRequest.objects.exists()


class TestStatus:
    def test_a_pending_request_shows_its_status_instead_of_the_form(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        req = VolunteerRequestFactory(
            tournament=public_tournament, user=volunteer, note="Weekends only"
        )
        req.leagues.set([ir])
        response = client.get(_url(public_tournament))
        html = response.content.decode()
        assert response.status_code == 200
        assert response.context["volunteer_request"] == req
        assert "pending" in html and "Weekends only" in html and "<code>IR</code>" in html
        assert 'name="first_name"' not in html

    def test_a_second_request_while_one_is_pending_is_refused(
        self, client, volunteer, public_tournament
    ):
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer)
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 200
        assert "volunteer_request" in response.context
        assert VolunteerRequest.objects.count() == 1

    def test_a_double_submit_keeps_one_pending_request(
        self, client, volunteer, public_tournament, monkeypatch
    ):
        """The second POST of a double click passes the status check before the first commits."""
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer)
        monkeypatch.setattr(VolunteerRequestView, "latest_request", None)
        response = client.post(_url(public_tournament), _payload())
        assert response["Location"] == _url(public_tournament)
        assert VolunteerRequest.objects.count() == 1
        assert not PendingToast.objects.exists()

    def test_pending_status_stays_visible_once_requests_close(
        self, client, volunteer, public_tournament
    ):
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer)
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        response = client.get(_url(public_tournament))
        assert response.status_code == 200
        assert "volunteer_request" in response.context

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_a_linked_referee_goes_to_my_matches(
        self, client, volunteer, public_tournament, method
    ):
        RefereeFactory(tournament=public_tournament, user=volunteer)
        response = getattr(client, method)(_url(public_tournament), _payload())
        assert response["Location"] == _my_matches(public_tournament)
        assert not VolunteerRequest.objects.exists()

    def test_an_approved_referee_sees_the_approval(self, client, volunteer, public_tournament):
        RefereeFactory(tournament=public_tournament, user=volunteer)
        req = VolunteerRequestFactory(
            tournament=public_tournament, user=volunteer, status="approved"
        )
        response = client.get(_url(public_tournament))
        assert response.status_code == 200
        assert response.context["volunteer_request"] == req
        assert _my_matches(public_tournament).encode() in response.content

    def test_after_a_denial_the_form_is_back(self, client, volunteer, public_tournament):
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer, status="denied")
        response = client.get(_url(public_tournament))
        assert b"declined your request" in response.content
        assert b'name="first_name"' in response.content
        client.post(_url(public_tournament), _payload())
        assert list(
            VolunteerRequest.objects.filter(user=volunteer).values_list("status", flat=True)
        ) == ["pending", "denied"]

    def test_a_denial_shows_when_requests_are_closed(self, client, volunteer, public_tournament):
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer, status="denied")
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        response = client.get(_url(public_tournament))
        assert response.status_code == 404
        assert b"declined your request" in response.content
        assert b"You can send a new one" not in response.content

    def test_an_approved_user_who_is_no_longer_a_referee_may_ask_again(
        self, client, volunteer, public_tournament
    ):
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer, status="approved")
        response = client.get(_url(public_tournament))
        assert b'name="first_name"' in response.content


@pytest.mark.usefixtures("_freeze_ratelimit_window")
class TestRateLimit:
    def test_submissions_are_limited_per_user(self, client, volunteer, public_tournament):
        LeagueFactory(tournament=public_tournament)  # every POST below misses it
        for _ in range(10):
            assert client.post(_url(public_tournament), _payload()).status_code == 200
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 429
        assert b"too many volunteer requests" in response.content
        # Reading the page is not limited, and other users are not affected.
        assert client.get(_url(public_tournament)).status_code == 200
        other = Client()
        other.force_login(UserFactory())
        assert other.post(_url(public_tournament), _payload()).status_code == 200

    def test_status_checks_do_not_count(self, client, volunteer, public_tournament):
        VolunteerRequestFactory(tournament=public_tournament, user=volunteer)
        for _ in range(11):
            assert client.post(_url(public_tournament), _payload()).status_code == 200
