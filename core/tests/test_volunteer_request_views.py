"""Volunteer requests (applied people): the request page and its status, and the decisions."""

import datetime
import logging
import re
import time
import types
import zoneinfo
from urllib.parse import quote

import django_ratelimit.core
import pytest
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.default_roles import default_roles_for, start_role_list
from core.models import JoinLink, PendingToast
from core.models_people import Person
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.views import join as join_views
from core.views import volunteer_request as volunteer_views
from core.views.volunteer_request import VolunteerRequestView
from core.volunteer_requests import record_application
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import (
    assert_access,
    give_permission,
    held_keys,
    make_caller,
    permission_assignments,
)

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
    return {"first_name": "Grace", "last_name": "Hopper", "note": "", "referee": "on", **overrides}


class TestAccess:
    def test_public_tournament(self, client_for, public_tournament):
        assert_access(
            client_for,
            _url(public_tournament),
            anon="login",
            viewer=200,
            referee=302,
            # Someone who already holds a role is sent back to the Dashboard (VA-03).
            scorer=302,
            host=302,
            region_admin=302,
        )

    def test_anonymous_callers_log_in_first_with_next(self, client, public_tournament):
        url = _url(public_tournament)
        response = client.get(url)
        assert response["Location"] == f"{reverse('accounts:login')}?next={quote(url)}"

    def test_private_tournament_is_hidden_and_closed(self, client_for, tournament):
        # Outsiders cannot tell it exists; members see that requests are closed.
        assert_access(client_for, _url(tournament), anon=404, viewer=404, referee=302, host=404)
        response = client_for("viewer").get(_url(tournament))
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
        assert not Person.objects.exists()

    @pytest.mark.parametrize("state", ["setting_off", "archived"])
    def test_closed_shows_before_signing_in(self, client, public_tournament, state):
        """A stale printed QR code says so without a sign-in round trip through the inbox."""
        if state == "setting_off":
            public_tournament.accept_volunteer_requests = False
        else:
            public_tournament.is_archived = True
        public_tournament.save()
        url = _url(public_tournament)
        response = client.get(url)
        assert response.status_code == 404
        html = response.content.decode()
        assert "not taking volunteer requests" in html
        assert 'name="first_name"' not in html
        # Someone who already asked can still sign in to see their request.
        assert f'href="{reverse("accounts:login")}?next={quote(url)}"' in html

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
        give_permission(UserFactory(), public_tournament, "soccer.scorekeeper")
        response = client.post(
            _url(public_tournament),
            _payload(first_name="Gracie", leagues=[ir.pk], note="Refereed at RoboCup 2025."),
        )
        assert response.status_code == 302
        assert response["Location"] == _url(public_tournament)
        req = Person.objects.get(user=volunteer)
        assert (req.tournament, req.user, req.status) == (public_tournament, volunteer, "applied")
        assert (req.first_name, req.last_name) == ("Gracie", "Hopper")
        assert req.application_note == "Refereed at RoboCup 2025."
        assert req.wish_leagues() == [ir]
        assert req.wants_referee is True and req.applied_at is not None
        toasts = PendingToast.objects.all()
        assert [t.recipient for t in toasts] == [host]
        assert toasts[0].text == f"Gracie Hopper asked to volunteer at {public_tournament.name}."
        # Asking makes nobody a referee or a member yet.
        assert not public_tournament.referees.exists()
        assert not public_tournament.memberships.filter(user=volunteer).exists()

    def test_a_host_makes_no_request_and_gets_no_toast(self, client, volunteer, public_tournament):
        # VA-03: someone who already holds a role has no use for a volunteer request.
        TournamentMembershipFactory(tournament=public_tournament, user=volunteer, role="host")
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 302
        assert not Person.objects.filter(user=volunteer).exists()
        assert not PendingToast.objects.exists()

    def test_leagues_are_required_when_the_tournament_has_any(
        self, client, volunteer, public_tournament
    ):
        LeagueFactory(tournament=public_tournament)
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 200
        assert "leagues" in response.context["form"].errors
        assert not Person.objects.exists()

    def test_no_league_field_without_leagues(self, client, volunteer, public_tournament):
        response = client.get(_url(public_tournament))
        assert "leagues" not in response.context["form"].fields
        client.post(_url(public_tournament), _payload())
        assert Person.objects.get().preferred_roles == []

    def test_a_foreign_league_is_rejected(self, client, volunteer, public_tournament):
        LeagueFactory(tournament=public_tournament)
        response = client.post(_url(public_tournament), _payload(leagues=[LeagueFactory().pk]))
        assert "leagues" in response.context["form"].errors
        assert not Person.objects.exists()

    def test_the_note_is_capped(self, client, volunteer, public_tournament):
        response = client.post(_url(public_tournament), _payload(note="x" * 1001))
        assert "note" in response.context["form"].errors
        assert not Person.objects.exists()


class TestStatus:
    def test_a_pending_request_shows_its_status_instead_of_the_form(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        req = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            application_note="Weekends only",
            leagues=[ir],
        )
        response = client.get(_url(public_tournament))
        html = response.content.decode()
        assert response.status_code == 200
        assert response.context["volunteer_request"] == req
        assert "pending" in html and "Weekends only" in html and "<code>IR</code>" in html
        assert 'name="first_name"' not in html

    def test_a_second_request_while_one_is_pending_is_refused(
        self, client, volunteer, public_tournament
    ):
        make_applicant(tournament=public_tournament, user=volunteer)
        response = client.post(_url(public_tournament), _payload())
        assert response.status_code == 200
        assert "volunteer_request" in response.context
        assert Person.objects.count() == 1

    def test_a_double_submit_keeps_one_pending_request(
        self, client, volunteer, public_tournament, monkeypatch
    ):
        """The second POST of a double click passes the status check before the first commits."""
        make_applicant(tournament=public_tournament, user=volunteer)
        monkeypatch.setattr(VolunteerRequestView, "person", None)
        response = client.post(_url(public_tournament), _payload())
        assert response["Location"] == _url(public_tournament)
        assert Person.objects.count() == 1
        assert not PendingToast.objects.exists()

    def test_pending_status_stays_visible_once_requests_close(
        self, client, volunteer, public_tournament
    ):
        make_applicant(tournament=public_tournament, user=volunteer)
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
        assert not Person.objects.exists()

    def test_an_approved_referee_sees_the_approval(self, client, volunteer, public_tournament):
        RefereeFactory(tournament=public_tournament, user=volunteer)
        req = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
        response = client.get(_url(public_tournament))
        assert response.status_code == 200
        assert response.context["volunteer_request"] == req
        assert _my_matches(public_tournament).encode() in response.content

    def test_after_a_denial_the_form_is_back(self, client, volunteer, public_tournament):
        make_applicant(tournament=public_tournament, user=volunteer, status="declined")
        response = client.get(_url(public_tournament))
        assert b"declined your request" in response.content
        assert b"You can send a new one" in response.content
        assert b'name="first_name"' in response.content
        client.post(_url(public_tournament), _payload())
        # Asking again puts the same person back on the wait list.
        assert list(Person.objects.filter(user=volunteer).values_list("status", flat=True)) == [
            "applied"
        ]

    def test_asking_again_prefills_the_last_requests_leagues_and_note(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        LeagueFactory(tournament=public_tournament, abbrev="VIS")
        make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="declined",
            application_note="Refereed 2025.",
            leagues=[ir],
        )
        response = client.get(_url(public_tournament))
        form = response.context["form"]
        assert list(form.initial["leagues"]) == [ir]
        assert form.initial["note"] == "Refereed 2025."
        assert (form.initial["first_name"], form.initial["last_name"]) == ("Grace", "Hopper")
        html = response.content.decode()
        assert re.search(rf'value="{ir.pk}"[^>]*checked', html)
        assert "Refereed 2025.</textarea>" in html

    def test_a_denial_shows_when_requests_are_closed(self, client, volunteer, public_tournament):
        make_applicant(tournament=public_tournament, user=volunteer, status="declined")
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        response = client.get(_url(public_tournament))
        assert response.status_code == 404
        assert b"declined your request" in response.content
        assert b"You can send a new one" not in response.content

    def test_an_approved_user_who_is_no_longer_a_referee_may_ask_again(
        self, client, volunteer, public_tournament
    ):
        make_applicant(tournament=public_tournament, user=volunteer, status="approved")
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
        make_applicant(tournament=public_tournament, user=volunteer)
        for _ in range(11):
            assert client.post(_url(public_tournament), _payload()).status_code == 200


def _decide_url(req):
    return reverse(
        "tournament:volunteer_request_decide", kwargs={"slug": req.tournament.slug, "pk": req.pk}
    )


def _referee_list(tournament):
    return reverse("tournament:referee_list", kwargs={"slug": tournament.slug})


def _approval_mails():
    return [m for m in mail.outbox if m.subject.startswith("You are a referee at")]


class TestDecide:
    @pytest.fixture
    def req(self, tournament):
        return make_applicant(
            tournament=tournament,
            user=UserFactory(email="grace@example.test"),
            first_name="Grace",
            last_name="Hopper",
        )

    def test_deciders_only_and_post_only(self, client_for, tournament, req):
        url = _decide_url(req)
        assert_access(
            client_for,
            url,
            method="post",
            data={"action": "deny"},
            anon=404,
            viewer=403,
            referee=302,  # Q11: referees decide too
            scorer=302,  # a role holder is an approved person: volunteers may decide
            host=302,
            region_admin=302,
        )
        assert client_for("host").get(url).status_code == 405

    def test_a_foreign_request_404s(self, host_client, tournament):
        foreign = make_applicant()
        url = reverse(
            "tournament:volunteer_request_decide",
            kwargs={"slug": tournament.slug, "pk": foreign.pk},
        )
        assert host_client.post(url, {"action": "approve"}).status_code == 404
        foreign.refresh_from_db()
        assert foreign.status == "applied"

    def test_an_unknown_action_changes_nothing(self, host_client, req):
        response = host_client.post(_decide_url(req), {"action": "maybe"})
        assert response["Location"] == reverse(
            "tournament:staff_roles", kwargs={"slug": req.tournament.slug}
        )
        req.refresh_from_db()
        assert req.status == "applied"

    def test_approve_enlists_the_requester(self, host_client, host, tournament, req):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        LeagueFactory(tournament=tournament, abbrev="VIS")
        req.set_referee_wishes([ir])
        req.save()
        response = host_client.post(_decide_url(req), {"action": "approve"})
        assert response["Location"] == reverse(
            "tournament:staff_roles", kwargs={"slug": tournament.slug}
        )

        req.refresh_from_db()
        assert (req.status, req.decided_by) == ("approved", host)
        assert req.decided_at is not None
        referee = Referee.objects.get(tournament=tournament, user=req.user)
        assert (referee.first_name, referee.last_name, referee.active) == ("Grace", "Hopper", True)
        assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [ir.pk]
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        windows = referee.availability.order_by("starts_at")
        assert [
            (w.starts_at.astimezone(tz).hour, w.ends_at.astimezone(tz).hour) for w in windows
        ] == [(9, 17)] * 3

        toast = PendingToast.objects.get(recipient=req.user)
        assert toast.level == "success"
        assert toast.text == f"You are now a referee at {tournament.name}."
        [message] = _approval_mails()
        assert message.to == ["grace@example.test"]
        assert message.subject == f"You are a referee at {tournament.name}"
        assert f"http://testserver{_my_matches(tournament)}" in message.body

    def test_approving_keeps_an_existing_staff_grant(self, host_client, tournament, req):
        from core.models import RoleAssignment
        from core.people import permission_role

        RoleAssignment.objects.create(
            person=req, role=permission_role(tournament, "soccer.scorekeeper")
        )
        host_client.post(_decide_url(req), {"action": "approve"})
        assert Referee.objects.filter(tournament=tournament, user=req.user).exists()
        assert permission_assignments(tournament, req.user, "soccer.scorekeeper").count() == 1

    def test_approving_an_existing_referee_just_marks_it_approved(
        self, host_client, tournament, req
    ):
        """E.g. they used the join link, or a host linked them, while the request waited."""
        LeagueFactory(tournament=tournament)
        req.set_referee_wishes([LeagueFactory(tournament=tournament)])
        req.save()
        referee = RefereeFactory(tournament=tournament, user=req.user, first_name="Gracie")
        host_client.post(_decide_url(req), {"action": "approve"})
        req.refresh_from_db()
        assert req.status == "approved"
        assert list(Referee.objects.filter(user=req.user)) == [referee]
        referee.refresh_from_db()
        assert referee.first_name == "Gracie"
        assert not referee.league_eligibilities.exists()
        assert len(_approval_mails()) == 1

    def test_approving_while_the_requester_joins_by_link(
        self, host_client, tournament, req, monkeypatch
    ):
        """The join link's referee lands between our check and our insert."""

        def joined_meanwhile(tournament, user, **kwargs):
            RefereeFactory(tournament=tournament, user=user)
            raise IntegrityError("referee_one_account_per_tournament")

        monkeypatch.setattr(volunteer_views, "enlist_referee", joined_meanwhile)
        response = host_client.post(_decide_url(req), {"action": "approve"})
        assert response.status_code == 302
        req.refresh_from_db()
        assert req.status == "approved"

    def test_a_double_click_approves_once(self, host_client, tournament, req):
        host_client.post(_decide_url(req), {"action": "approve"})
        response = host_client.post(_decide_url(req), {"action": "approve"}, follow=True)
        assert b"was already decided" in response.content
        assert Referee.objects.filter(user=req.user).count() == 1
        assert len(_approval_mails()) == 1
        assert PendingToast.objects.filter(recipient=req.user).count() == 1

    def test_a_denied_request_cannot_be_approved(self, host_client, tournament, req):
        host_client.post(_decide_url(req), {"action": "deny"})
        host_client.post(_decide_url(req), {"action": "approve"})
        req.refresh_from_db()
        assert req.status == "declined"
        assert not Referee.objects.exists()

    def test_approval_is_one_transaction(self, host_client, tournament, req, monkeypatch):
        def fail(referee, leagues, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(join_views, "fill_availability_from_time_window", fail)
        with pytest.raises(RuntimeError):
            host_client.post(_decide_url(req), {"action": "approve"})
        req.refresh_from_db()
        assert req.status == "applied"
        assert not Referee.objects.exists()
        assert not mail.outbox

    def test_deny_creates_nothing_and_tells_the_requester(self, host_client, host, tournament, req):
        response = host_client.post(_decide_url(req), {"action": "deny"})
        assert response["Location"] == reverse(
            "tournament:staff_roles", kwargs={"slug": tournament.slug}
        )
        req.refresh_from_db()
        assert (req.status, req.decided_by) == ("declined", host)
        assert req.decided_at is not None
        assert not Referee.objects.exists()
        assert PendingToast.objects.get(recipient=req.user).level == "warning"
        [message] = mail.outbox
        assert message.to == ["grace@example.test"]
        assert "declined" in message.subject

    def test_denying_an_existing_referee_does_not_tell_them_they_were_declined(
        self, host_client, tournament, req
    ):
        """E.g. they used the join link while the request waited; the host clears it."""
        referee = RefereeFactory(tournament=tournament, user=req.user, active=True)
        response = host_client.post(_decide_url(req), {"action": "deny"}, follow=True)
        req.refresh_from_db()
        assert req.status == "declined"
        referee.refresh_from_db()
        assert referee.active
        assert not PendingToast.objects.filter(recipient=req.user).exists()
        assert not mail.outbox
        assert b"who is already a referee" in response.content

    def test_the_denial_email_invites_a_new_request(self, host_client, public_tournament):
        req = make_applicant(
            tournament=public_tournament, user=UserFactory(email="grace@example.test")
        )
        host_client.post(_decide_url(req), {"action": "deny"})
        [message] = mail.outbox
        assert "send a new request" in message.body
        assert f"http://testserver{_url(public_tournament)}" in message.body

    def test_the_denial_email_has_no_link_once_requests_are_closed(
        self, host_client, public_tournament
    ):
        req = make_applicant(
            tournament=public_tournament, user=UserFactory(email="grace@example.test")
        )
        public_tournament.accept_volunteer_requests = False
        public_tournament.save()
        host_client.post(_decide_url(req), {"action": "deny"})
        [message] = mail.outbox
        assert "send a new request" not in message.body
        assert _url(public_tournament) not in message.body
        assert "Contact the organizers" in message.body

    @pytest.mark.parametrize(
        ("action", "toast", "inline"),
        [
            ("deny", "was declined.", "declined your request"),
            ("approve", "You are now a referee", "approved your request"),
        ],
    )
    def test_the_status_page_shows_the_decision_once(
        self, host_client, public_tournament, action, toast, inline
    ):
        user = UserFactory()
        req = make_applicant(tournament=public_tournament, user=user)
        host_client.post(_decide_url(req), {"action": action})
        requester = Client()
        requester.force_login(user)
        html = requester.get(_url(public_tournament)).content.decode()
        assert inline in html
        assert toast not in html
        # Consumed by the page, so it does not pop up on the next one either.
        assert toast not in requester.get(reverse("core:home")).content.decode()

    def test_the_decision_toast_still_shows_on_other_pages(self, host_client, public_tournament):
        user = UserFactory()
        req = make_applicant(tournament=public_tournament, user=user)
        host_client.post(_decide_url(req), {"action": "deny"})
        requester = Client()
        requester.force_login(user)
        html = requester.get(reverse("core:home")).content.decode()
        assert f"Your request to volunteer at {public_tournament.name} was declined." in html

    def test_after_a_denial_the_user_may_ask_again(self, host_client, public_tournament):
        user = UserFactory()
        req = make_applicant(tournament=public_tournament, user=user)
        host_client.post(_decide_url(req), {"action": "deny"})
        requester = Client()
        requester.force_login(user)
        requester.post(_url(public_tournament), _payload())
        req.refresh_from_db()
        assert (req.status, req.decided_by, req.decided_at) == ("applied", None, None)

    @pytest.mark.parametrize("action", ["approve", "deny"])
    def test_a_mail_outage_is_logged_not_raised(
        self, host_client, tournament, req, monkeypatch, caplog, action
    ):
        def dead_send_mail(**_kwargs):
            raise OSError("simulated outage")

        monkeypatch.setattr(volunteer_views, "send_mail", dead_send_mail)
        with caplog.at_level(logging.WARNING, logger="core.views.volunteer"):
            response = host_client.post(_decide_url(req), {"action": action})
        assert response.status_code == 302
        req.refresh_from_db()
        assert req.status == {"approve": "approved", "deny": "declined"}[action]
        assert PendingToast.objects.filter(recipient=req.user).exists()
        assert any("simulated outage" in r.getMessage() for r in caplog.records)


class TestHostSection:
    def _html(self, client, tournament):
        return client.get(
            reverse("tournament:staff_roles", kwargs={"slug": tournament.slug})
        ).content.decode()

    def test_hosts_see_pending_requests(self, client_for, tournament):
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        pending = make_applicant(
            tournament=tournament,
            user=UserFactory(email="pending@example.test"),
            last_name="Pending",
            application_note="Free on Saturday",
            leagues=[ir],
        )
        make_applicant(tournament=tournament, last_name="Decided", status="declined")
        make_applicant(last_name="Elsewhere")
        html = self._html(client_for("host"), tournament)
        assert 'id="waiting-for-approval"' in html
        assert "Ada Pending" in html and "pending@example.test" in html
        assert "Free on Saturday" in html and "<code>IR</code>" in html
        assert f'action="{_decide_url(pending)}"' in html
        assert 'value="approve"' in html and 'value="deny"' in html
        assert "Decided" not in html and "Elsewhere" not in html

    @pytest.mark.parametrize("role", ["scorer", "referee", "viewer", "anon"])
    def test_others_do_not(self, client_for, public_tournament, role):
        make_applicant(tournament=public_tournament, user=UserFactory(email="pending@example.test"))
        html = self._html(client_for(role), public_tournament)
        assert "waiting-for-approval" not in html
        assert "pending@example.test" not in html

    def test_flags_a_requester_who_is_already_a_referee(self, client_for, tournament):
        joined = make_applicant(tournament=tournament, last_name="Joined")
        RefereeFactory(tournament=tournament, user=joined.user)
        waiting = make_applicant(tournament=tournament, last_name="Waiting")
        RefereeFactory(user=waiting.user)  # a referee elsewhere is not one here
        response = client_for("host").get(
            reverse("tournament:staff_roles", kwargs={"slug": tournament.slug})
        )
        flags = {
            req.last_name: req.already_referee for req in response.context["volunteer_requests"]
        }
        assert flags == {"Joined": True, "Waiting": False}
        html = response.content.decode()
        assert html.count('<span class="pill ok">already a referee</span>') == 1
        assert html.count("They stay a referee and are not notified.") == 1
        assert html.count("They get an email and can ask again later.") == 1

    def test_no_section_without_pending_requests(self, client_for, tournament):
        assert 'id="waiting-for-approval"' not in self._html(client_for("host"), tournament)


class TestApprovalExplainsRoles:
    def test_role_ticks_are_open_with_a_one_line_explanation(self, client_for, tournament):
        make_applicant(tournament=tournament, last_name="Pending")
        html = (
            client_for("host")
            .get(reverse("tournament:staff_roles", kwargs={"slug": tournament.slug}))
            .content.decode()
        )
        assert '<details class="text-start mb-1" open>' in html
        assert "Untick any to leave it out." in html

    def test_an_empty_list_says_hosts_can_add_referees_themselves(self, client_for, tournament):
        html = client_for("host").get(_referee_list(tournament)).content.decode()
        assert "Add one yourself" in html and "approve the requests" in html


class TestHomeShowsPendingRequest:
    def test_requester_sees_the_pending_state(self, client):
        request = make_applicant()
        client.force_login(request.user)
        html = client.get(reverse("core:home")).content.decode()
        assert "Waiting for approval" in html
        assert request.tournament.name in html

    def test_a_decided_request_is_not_shown(self, client):
        request = make_applicant(status="declined")
        client.force_login(request.user)
        assert "Waiting for approval" not in client.get(reverse("core:home")).content.decode()


class TestDashboardCount:
    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    def test_hosts_see_the_pending_count(self, client_for, tournament):
        make_applicant(tournament=tournament)
        make_applicant(tournament=tournament)
        make_applicant(tournament=tournament, status="approved")
        html = self._html(client_for("host"), tournament)
        assert 'title="Waiting for approval (2)"' in html
        assert "awaiting your review" not in html

    @pytest.mark.parametrize("role", ["scorer", "referee", "anon"])
    def test_others_do_not(self, client_for, public_tournament, role):
        make_applicant(tournament=public_tournament)
        assert "awaiting your review" not in self._html(client_for(role), public_tournament)

    def test_nothing_without_pending_requests(self, client_for, tournament):
        assert "awaiting your review" not in self._html(client_for("host"), tournament)


class TestTournamentPage:
    """The public "volunteer" panel with its QR code on the tournament dashboard."""

    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    @pytest.mark.parametrize("role", ["anon", "viewer", "referee"])
    def test_everyone_sees_it_on_a_public_tournament(self, client_for, public_tournament, role):
        html = self._html(client_for(role), public_tournament)
        link = f"http://testserver{_url(public_tournament)}"
        assert "Volunteer as a referee" in html
        assert f'value="{link}"' in html
        assert f'href="{link}"' in html
        assert 'class="join-qr-svg"' in html
        assert 'data-copy-target="volunteer-url"' in html
        assert html.count("js/join_link.js") == 1

    def test_it_comes_after_the_leagues(self, client_for, public_tournament):
        """Signed-out spectators have no sidebar; the leagues panel is their way to standings."""
        league = LeagueFactory(tournament=public_tournament, abbrev="IR")
        html = self._html(client_for("anon"), public_tournament)
        league_url = reverse(
            "tournament:league_detail", kwargs={"slug": public_tournament.slug, "abbrev": "IR"}
        )
        assert league.name in html
        assert html.index(f'href="{league_url}"') < html.index('id="volunteer-title"')

    @pytest.mark.parametrize("state", ["private", "setting_off", "archived"])
    def test_hidden_while_requests_are_closed(self, client_for, public_tournament, state):
        if state == "private":
            public_tournament.is_public = False
        elif state == "setting_off":
            public_tournament.accept_volunteer_requests = False
        else:
            public_tournament.is_archived = True
        public_tournament.save()
        html = self._html(client_for("host"), public_tournament)
        assert "Volunteer as a referee" not in html
        assert _url(public_tournament) not in html
        assert 'class="join-qr-svg"' not in html
        assert "js/join_link.js" not in html

    def test_loads_the_copy_script_once_beside_the_join_link(self, client_for, public_tournament):
        JoinLink.create_for(public_tournament)
        html = self._html(client_for("referee"), public_tournament)
        assert "Invite people" in html and "Volunteer as a referee" in html
        assert html.count('class="join-qr-svg"') == 2
        assert html.count("js/join_link.js") == 1

    def test_each_qr_code_says_which_link_it_is(self, client_for, public_tournament):
        """Both codes on one page need distinct accessible names for screen readers."""
        JoinLink.create_for(public_tournament)
        html = self._html(client_for("referee"), public_tournament)
        assert re.findall(r"<title>([^<]*)</title>", html.split("</head>", 1)[1]) == [
            "QR code for the join link Referees",
            "QR code for the volunteer request link",
        ]


class TestAcceptingMakesAVolunteer:
    """#354: accepting a request approves the person (and makes a referee if ticked)."""

    @pytest.fixture
    def pending(self, tournament):
        league = LeagueFactory(tournament=tournament, abbrev="SIR")
        return make_applicant(
            tournament=tournament, user=UserFactory(email="grace@example.test"), leagues=[league]
        )

    def test_a_volunteer_row_and_a_referee_with_the_default_roles(self, host_client, pending):
        start_role_list(pending.tournament)
        host_client.post(_decide_url(pending), {"action": "approve"})
        volunteer = pending.tournament.people.get(user=pending.user)
        assert (volunteer.status, volunteer.email, volunteer.league_type) == (
            "approved",
            "grace@example.test",
            "soccer",
        )
        assert Referee.objects.filter(tournament=pending.tournament, user=pending.user).exists()
        keys = held_keys(pending.tournament, pending.user)
        defaults = default_roles_for(pending.tournament, self_added=False)
        assert keys == {role.permission for role in defaults} and keys

    def test_not_ticking_refereeing_makes_only_the_volunteer(self, host_client, pending):
        pending.wants_referee = False
        pending.save()
        host_client.post(_decide_url(pending), {"action": "approve"})
        assert pending.tournament.people.filter(user=pending.user).exists()
        assert not Referee.objects.filter(user=pending.user).exists()

    def test_an_existing_volunteer_is_reused(self, client, volunteer, public_tournament):
        existing = Person.objects.create(
            tournament=public_tournament, first_name="G", last_name="H", email=volunteer.email
        )
        client.post(_url(public_tournament), _payload())
        existing.refresh_from_db()
        assert existing.user == volunteer
        # Someone a host already added keeps their status and name; the wishes are updated.
        assert (existing.status, existing.first_name, existing.wants_referee) == (
            "approved",
            "G",
            True,
        )
        assert public_tournament.people.count() == 1

    def test_an_approved_person_keeps_decision_wishes_and_referee_offer(
        self, client, volunteer, public_tournament
    ):
        ir = LeagueFactory(tournament=public_tournament, abbrev="IR")
        vis = LeagueFactory(tournament=public_tournament, abbrev="VIS")
        host = UserFactory()
        applied_at = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="approved",
            applied_at=applied_at,
            decided_by=host,
            decided_at=applied_at,
            leagues=[ir],
        )
        with transaction.atomic():
            record_application(
                public_tournament,
                volunteer,
                first_name="X",
                last_name="Y",
                leagues=[vis, ir],
                wants_referee=False,
            )
            volunteer_views.approve(person, decided_by=UserFactory())
        person.refresh_from_db()
        assert (person.status, person.decided_by, person.decided_at) == (
            "approved",
            host,
            applied_at,
        )
        assert person.applied_at == applied_at and person.wants_referee is True
        assert person.wish_leagues() == [ir, vis]

    def test_the_request_form_asks_whether_they_referee(self, client, volunteer, public_tournament):
        LeagueFactory(tournament=public_tournament, abbrev="IR")
        client.post(_url(public_tournament), _payload(referee=""))  # no leagues, no refereeing
        assert public_tournament.people.get(user=volunteer).wants_referee is False


class TestWhoMayDecide:
    @pytest.fixture
    def pending(self, tournament):
        start_role_list(tournament)  # what an accepted applicant gets
        soccer = LeagueFactory(tournament=tournament, abbrev="SIR", league_type="soccer")
        return make_applicant(tournament=tournament, leagues=[soccer])

    def _as(self, tournament, role=None, *, volunteer=False):
        user = make_caller(role, tournament) if role else UserFactory()
        if volunteer:
            # A role holder already is an approved person here.
            Person.objects.get_or_create(
                tournament=tournament,
                user=user,
                defaults={"first_name": "V", "last_name": "V", "email": f"v{user.pk}@example.test"},
            )
        client = Client()
        client.force_login(user)
        return client

    @pytest.mark.parametrize(
        ("role", "allowed"),
        [
            ("host", True),
            ("region_admin", True),
            ("soccer.committee", True),
            ("rescue.committee", False),
            ("soccer.scorekeeper", False),
            ("viewer", False),
            ("referee", True),  # Q11: referees decide while the tournament allows it
        ],
    )
    def test_roles(self, tournament, pending, role, allowed):
        # Committee scope alone: a role holder is an approved person, so the volunteers'
        # setting would let every one of them decide.
        tournament.volunteers_may_decide_requests = False
        tournament.save(update_fields=["volunteers_may_decide_requests"])
        response = self._as(tournament, role).post(_decide_url(pending), {"action": "approve"})
        assert response.status_code == (302 if allowed else 403)
        pending.refresh_from_db()
        assert (pending.status == "approved") is allowed

    def test_a_committee_decides_a_request_naming_no_league(self, tournament):
        req = make_applicant(tournament=tournament)
        client = self._as(tournament, "rescue.committee")
        assert client.post(_decide_url(req), {"action": "deny"}).status_code == 302

    def test_another_volunteer_may_decide_while_the_setting_is_on(self, tournament, pending):
        assert tournament.volunteers_may_decide_requests is True
        client = self._as(tournament, volunteer=True)
        assert client.post(_decide_url(pending), {"action": "approve"}).status_code == 302
        pending.refresh_from_db()
        assert pending.status == "approved"

    def test_not_when_the_setting_is_off(self, tournament, pending):
        tournament.volunteers_may_decide_requests = False
        tournament.save()
        client = self._as(tournament, volunteer=True)
        assert client.post(_decide_url(pending), {"action": "approve"}).status_code == 403
        pending.refresh_from_db()
        assert pending.status == "applied"

    def test_a_volunteer_of_another_tournament_may_not(self, tournament, pending):
        other = TournamentFactory()
        client = self._as(other, volunteer=True)
        assert client.post(_decide_url(pending), {"action": "approve"}).status_code == 403

    def test_nobody_decides_their_own_request(self, tournament, pending):
        RefereeFactory(tournament=tournament, user=pending.user)  # referees decide (Q11)
        client = Client()
        client.force_login(pending.user)
        assert client.post(_decide_url(pending), {"action": "approve"}).status_code == 403

    def test_a_peer_acceptance_follows_the_self_added_setting(self, tournament, pending):
        # The peer holds a role, so there is something to pass on (Q11a).
        peer = self._as(tournament, volunteer=True)
        give_permission(
            Person.objects.get(tournament=tournament, status="approved").user,
            tournament,
            "soccer.scorekeeper",
        )
        peer.post(_decide_url(pending), {"action": "approve"})
        assert held_keys(tournament, pending.user)
        other = make_applicant(tournament=tournament)
        tournament.default_roles_for_self_added = False
        tournament.save()
        self._as(tournament, "soccer.scorekeeper", volunteer=True).post(
            _decide_url(other), {"action": "approve"}
        )
        assert not held_keys(tournament, other.user)
        assert tournament.people.filter(user=other.user).exists()  # still a volunteer

    def test_a_peer_grants_only_the_roles_they_hold(self, tournament, pending):
        # V5-1: no committee roles and no roles the approver lacks.
        self._as(tournament, "soccer.scorekeeper", volunteer=True).post(
            _decide_url(pending), {"action": "approve"}
        )
        roles = held_keys(tournament, pending.user)
        assert roles == {"soccer.scorekeeper"}

    def test_a_peer_without_roles_grants_none(self, tournament, pending):
        self._as(tournament, volunteer=True).post(_decide_url(pending), {"action": "approve"})
        assert not held_keys(tournament, pending.user)
        assert tournament.people.filter(user=pending.user).exists()

    def test_a_host_acceptance_ignores_the_self_added_setting(
        self, tournament, pending, host_client
    ):
        tournament.default_roles_for_self_added = False
        tournament.save()
        host_client.post(_decide_url(pending), {"action": "approve"})
        assert held_keys(tournament, pending.user)

    def test_deciders_see_their_requests_on_the_dashboard(self, tournament, pending):
        page = self._as(tournament, "soccer.committee").get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert [r.pk for r in page.context["decidable_requests"]] == [pending.pk]
        page = self._as(tournament, "rescue.committee").get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert page.context["decidable_requests"] == []
