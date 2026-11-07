"""Referee self-join: /join/, /join/<code>/ and the host's join code actions."""

import datetime
import time
import types
import zoneinfo
from urllib.parse import quote

import django_ratelimit.core
import pytest
from django.core.cache import cache
from django.db import IntegrityError
from django.urls import reverse

from core.models import PendingToast, StaffGrant, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.views import join as join_views
from core.views.join import JoinView
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

ENTRY_URL = reverse("core:join")


def _join_url(code):
    return reverse("core:join_code", args=[code])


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
def code(tournament):
    """Joining on for the (private) ``tournament``."""
    return tournament.rotate_join_code()


@pytest.fixture
def joiner(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


def _my_matches(tournament):
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


class TestEntryPage:
    def test_anyone_gets_the_form(self, client):
        response = client.get(ENTRY_URL)
        assert response.status_code == 200
        assert b'name="code"' in response.content

    def test_a_typed_code_is_normalised_and_followed(self, client):
        response = client.get(ENTRY_URL, {"code": " abcd-2345 "})
        assert response.status_code == 302
        assert response["Location"] == _join_url("ABCD2345")

    def test_a_malformed_code_re_renders_with_an_error(self, client):
        response = client.get(ENTRY_URL, {"code": "nope"})
        assert response.status_code == 200
        assert b"8 letters and digits" in response.content

    def test_topbar_login_link_carries_no_next(self, client):
        """Like /r/<token>/, join paths carry a secret, so they never ride in ``next``."""
        html = client.get(ENTRY_URL, {"code": "bad"}).content.decode()
        topbar = html[html.index('<header class="topbar"') : html.index("</header>")]
        assert f'href="{reverse("accounts:login")}"' in topbar
        assert "next=" not in topbar

    def test_home_page_has_a_join_code_box(self, client):
        html = client.get("/").content.decode()
        assert f'action="{ENTRY_URL}"' in html
        assert 'name="code"' in html


class TestJoinPage:
    def test_anonymous_callers_log_in_first_with_next(self, client, code):
        for url in (_join_url(code), _join_url("ZZZZZZZZ")):
            response = client.get(url)
            assert response.status_code == 302
            assert response["Location"] == f"{reverse('accounts:login')}?next={quote(url)}"

    def test_the_login_page_says_why_a_qr_scanner_is_signing_in(self, client, code):
        hint = b"Sign in to join a tournament as a referee."
        # The same words for a valid and an unknown code: the hint reveals nothing.
        for url in (_join_url(code), _join_url("ZZZZZZZZ")):
            assert hint in client.get(url, follow=True).content
        assert hint not in client.get(reverse("accounts:login"), {"next": "/t/x/"}).content
        assert hint not in client.get(reverse("accounts:login")).content

    def test_lowercase_code_redirects_to_the_canonical_url(self, client, joiner, code):
        response = client.get(_join_url(code.lower()))
        assert response["Location"] == _join_url(code)

    @pytest.mark.parametrize("state", ["unknown", "disabled", "archived", "malformed"])
    def test_invalid_codes_are_refused(self, client, joiner, tournament, code, state):
        url = _join_url(code)
        if state == "unknown":
            url = _join_url("ZZZZZZZZ")
        elif state == "disabled":
            tournament.disable_join()
        elif state == "archived":
            tournament.is_archived = True
            tournament.save(update_fields=["is_archived"])
        else:
            url = _join_url("0000")
        response = client.get(url)
        assert response.status_code == 404
        assert b"join link isn" in response.content

    def test_shows_the_tournament_and_prefills_names(self, client, joiner, tournament, code):
        LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
        html = client.get(_join_url(code)).content.decode()
        assert tournament.name in html
        assert 'value="Grace"' in html and 'value="Hopper"' in html
        # The checkbox says just the league; the heading already names the tournament.
        assert '<label class="form-check-label" for="id_leagues_0">Infrared</label>' in html

    def test_join_creates_referee_eligibility_membership_and_toasts(
        self, client, joiner, tournament, code
    ):
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        LeagueFactory(tournament=tournament, abbrev="VIS")
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        TournamentMembershipFactory(
            tournament=tournament, role="host", user=UserFactory(is_active=False)
        )
        StaffGrant.objects.create(
            user=UserFactory(), tournament=tournament, role="soccer.scorekeeper"
        )
        response = client.post(
            _join_url(code), {"first_name": "Grace", "last_name": "Hopper", "leagues": [ir.pk]}
        )
        assert response.status_code == 302
        assert response["Location"] == _my_matches(tournament)
        referee = Referee.objects.get(tournament=tournament, user=joiner)
        assert (referee.first_name, referee.last_name, referee.active) == ("Grace", "Hopper", True)
        assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [ir.pk]
        toasts = PendingToast.objects.all()
        assert [t.recipient for t in toasts] == [host]
        assert toasts[0].text == f"Grace Hopper joined {tournament.name} as a referee."
        # The private tournament is now visible to the new referee.
        assert client.get(_my_matches(tournament)).status_code == 200

    def test_the_hosts_join_toast_renders_as_info_not_error(self, client, joiner, tournament, code):
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        client.force_login(host)
        html = client.get(reverse("core:home")).content.decode()
        assert '<div class="alert alert-info"' in html
        assert f"Grace Hopper joined {tournament.name} as a referee." in html
        assert "alert-danger" not in html

    def test_the_sidebar_has_no_tournament_section_for_a_non_member(
        self, client, joiner, public_tournament, code
    ):
        """/join/ is not a tournament page: no nav counts or links that only members get."""
        league = LeagueFactory(tournament=public_tournament, abbrev="IR")
        TeamFactory(league=league)
        html = client.get(_join_url(code)).content.decode()
        start = html.index('<aside class="sidebar"')
        sidebar = html[start : html.index("</aside>", start)]
        assert f'<div class="side-section">{public_tournament.name}</div>' not in sidebar
        assert '<span class="count">' not in sidebar
        assert public_tournament.name in html  # the page itself still names it

    def test_an_existing_role_is_kept_and_a_joining_host_gets_no_toast(
        self, client, joiner, tournament, code
    ):
        TournamentMembershipFactory(tournament=tournament, user=joiner, role="host")
        client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert Referee.objects.filter(tournament=tournament, user=joiner).exists()
        membership = TournamentMembership.objects.get(tournament=tournament, user=joiner)
        assert membership.role == TournamentMembership.Role.HOST
        assert not PendingToast.objects.exists()

    def test_join_adds_availability_from_the_chosen_leagues_hours(
        self, client, joiner, tournament, code
    ):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        early = LeagueFactory(
            tournament=tournament, day_starts_at=datetime.time(8), day_ends_at=datetime.time(12)
        )
        inherits = LeagueFactory(tournament=tournament)
        client.post(
            _join_url(code),
            {"first_name": "Grace", "last_name": "Hopper", "leagues": [early.pk, inherits.pk]},
        )
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        windows = Referee.objects.get(user=joiner).availability.order_by("starts_at")
        days = [tournament.start_date + datetime.timedelta(days=n) for n in range(3)]
        assert [(w.starts_at.astimezone(tz), w.ends_at.astimezone(tz)) for w in windows] == [
            (
                datetime.datetime.combine(day, datetime.time(8), tzinfo=tz),
                datetime.datetime.combine(day, datetime.time(17), tzinfo=tz),
            )
            for day in days
        ]

    def test_join_without_a_time_window_adds_no_availability(
        self, client, joiner, tournament, code
    ):
        client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert not Referee.objects.get(user=joiner).availability.exists()

    def test_availability_is_part_of_the_join_transaction(
        self, client, joiner, tournament, code, monkeypatch
    ):
        def fail(referee, leagues, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(join_views, "fill_availability_from_time_window", fail)
        with pytest.raises(RuntimeError):
            client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert not Referee.objects.exists()
        assert not TournamentMembership.objects.filter(user=joiner).exists()

    def test_leagues_are_required_when_the_tournament_has_any(
        self, client, joiner, tournament, code
    ):
        LeagueFactory(tournament=tournament)
        response = client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert response.status_code == 200
        assert "leagues" in response.context["form"].errors
        assert not Referee.objects.exists()
        # The checkboxes are a named group, and the error has an id of its own.
        html = response.content.decode()
        assert '<legend class="form-label">Leagues</legend>' in html
        assert 'for=""' not in html
        assert 'aria-describedby="id_leagues_errors"' in html
        assert '<span id="id_leagues_errors"' in html

    def test_no_league_field_without_leagues(self, client, joiner, tournament, code):
        response = client.get(_join_url(code))
        assert "leagues" not in response.context["form"].fields
        client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert Referee.objects.get(user=joiner).league_eligibilities.count() == 0

    def test_a_foreign_league_is_rejected(self, client, joiner, tournament, code):
        LeagueFactory(tournament=tournament)
        foreign = LeagueFactory()
        response = client.post(
            _join_url(code),
            {"first_name": "Grace", "last_name": "Hopper", "leagues": [foreign.pk]},
        )
        assert "leagues" in response.context["form"].errors
        assert not Referee.objects.exists()

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_an_already_linked_user_goes_to_my_matches(
        self, client, joiner, tournament, code, method
    ):
        RefereeFactory(tournament=tournament, user=joiner)
        response = getattr(client, method)(
            _join_url(code), {"first_name": "Again", "last_name": "Again"}
        )
        assert response["Location"] == _my_matches(tournament)
        assert Referee.objects.filter(user=joiner).count() == 1

    def test_a_double_submit_lands_on_my_matches(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """The second POST of a double click passes dispatch before the first commits."""
        RefereeFactory(tournament=tournament, user=joiner)
        monkeypatch.setattr(JoinView, "existing_referee", None)
        response = client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert response["Location"] == _my_matches(tournament)
        assert Referee.objects.filter(user=joiner).count() == 1

    def test_any_other_integrity_error_is_not_passed_off_as_a_double_submit(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """E.g. a league deleted mid-join: the join rolled back, so my-matches would 404."""

        def clash(referee, leagues, **kwargs):
            raise IntegrityError("soccer_refereeavail_ends_after_start")

        monkeypatch.setattr(join_views, "fill_availability_from_time_window", clash)
        with pytest.raises(IntegrityError):
            client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert not Referee.objects.exists()
        assert not TournamentMembership.objects.filter(user=joiner).exists()


@pytest.mark.usefixtures("_freeze_ratelimit_window")
class TestRateLimit:
    def test_only_failed_lookups_count(self, client, joiner, code):
        for _ in range(25):
            assert client.get(_join_url(code)).status_code == 200
        for _ in range(20):
            assert client.get(_join_url("ZZZZZZZZ")).status_code == 404
        response = client.get(_join_url("ZZZZZZZZ"))
        assert response.status_code == 429
        assert b"Too many attempts" in response.content
        # Once limited, even a valid code waits: guessing must not be able to confirm a hit.
        assert client.get(_join_url(code)).status_code == 429

    def test_the_limit_is_per_ip(self, client, joiner, code):
        for _ in range(21):
            client.get(_join_url("ZZZZZZZZ"), REMOTE_ADDR="198.51.100.1")
        assert client.get(_join_url(code), REMOTE_ADDR="198.51.100.2").status_code == 200


class TestJoinCodeActions:
    def _url(self, tournament):
        return reverse("tournament:referee_join_code", kwargs={"slug": tournament.slug})

    def test_host_only_and_post_only(self, client_for, tournament):
        url = self._url(tournament)
        assert_access(
            client_for,
            url,
            method="post",
            data={"action": "enable"},
            anon=404,
            viewer=403,
            referee=403,
            scorer=403,
            host=302,
            region_admin=302,
        )
        assert client_for("host").get(url).status_code == 405

    def test_enable_rotate_disable(self, client_for, tournament):
        client, url = client_for("host"), self._url(tournament)
        response = client.post(url, {"action": "enable"})
        assert response["Location"] == reverse(
            "tournament:referee_list", kwargs={"slug": tournament.slug}
        )
        tournament.refresh_from_db()
        first = tournament.join_code
        assert first
        client.post(url, {"action": "enable"})  # already on: keeps the code
        tournament.refresh_from_db()
        assert tournament.join_code == first
        client.post(url, {"action": "rotate"})
        tournament.refresh_from_db()
        assert tournament.join_code not in (None, first)
        client.post(url, {"action": "disable"})
        tournament.refresh_from_db()
        assert tournament.join_code is None

    def test_unknown_action_changes_nothing(self, client_for, tournament, code):
        client_for("host").post(self._url(tournament), {"action": "explode"})
        tournament.refresh_from_db()
        assert tournament.join_code == code


QR_MARKER = 'class="join-qr-svg"'


class TestHostPanel:
    def _html(self, client, tournament):
        url = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    @pytest.mark.parametrize(
        ("role", "shown"),
        [
            ("host", True),
            ("region_admin", True),
            ("scorer", False),
            ("referee", False),
            ("viewer", False),
            ("anon", False),
        ],
    )
    def test_only_hosts_see_it(self, client_for, public_tournament, code, role, shown):
        html = self._html(client_for(role), public_tournament)
        assert (QR_MARKER in html) is shown
        assert (code in html) is shown
        assert ("join-code/" in html) is shown

    def test_shows_link_qr_and_code_when_on(self, client_for, tournament, code):
        html = self._html(client_for("host"), tournament)
        assert f'value="http://testserver/join/{code}/"' in html
        assert QR_MARKER in html
        assert 'data-copy-target="join-url"' in html
        assert 'value="rotate"' in html and 'value="disable"' in html
        assert "js/join_link.js" in html

    def test_offers_to_turn_it_on_when_off(self, client_for, tournament):
        html = self._html(client_for("host"), tournament)
        assert 'value="enable"' in html
        assert QR_MARKER not in html

    @pytest.mark.parametrize(
        ("members", "joining", "note"),
        [
            (True, True, "also see it on its main page, even referees you deactivate or delete"),
            (True, False, "Once it is on, organizers, editors and referees"),
            (False, True, "Only organizers see the link, on this page."),
            (False, False, "Only organizers see the link, on this page."),
        ],
    )
    def test_says_who_else_sees_the_link(self, client_for, tournament, members, joining, note):
        tournament.show_join_link_to_members = members
        tournament.save(update_fields=["show_join_link_to_members"])
        if joining:
            tournament.rotate_join_code()
        html = " ".join(self._html(client_for("host"), tournament).split())
        assert note in html
        edit_url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
        assert f'<a href="{edit_url}">Change who sees it</a>' in html


class TestDashboardInvite:
    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    @pytest.mark.parametrize(
        ("role", "shown"),
        [
            ("host", True),
            ("scorer", True),
            ("referee", True),
            ("region_admin", True),  # not a member; hosts' Referees page has it
            ("viewer", False),
            ("anon", False),
        ],
    )
    def test_members_see_it(self, client_for, public_tournament, code, role, shown):
        html = self._html(client_for(role), public_tournament)
        assert ("Invite referees" in html) is shown
        assert (code in html) is shown

    @pytest.mark.parametrize("state", ["setting_off", "joining_off", "archived"])
    def test_hidden(self, client_for, tournament, code, state):
        if state == "setting_off":
            tournament.show_join_link_to_members = False
        elif state == "joining_off":
            tournament.join_code = None
        else:
            tournament.is_archived = True
        tournament.save()
        html = self._html(client_for("referee"), tournament)
        assert "Invite referees" not in html
        assert QR_MARKER not in html
