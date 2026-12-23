"""Referee self-join: /join/, /join/<code>/ and the host's join code actions."""

import datetime
import re
import time
import types
import zoneinfo
from urllib.parse import quote

import django_ratelimit.core
import pytest
from django.core.cache import cache
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

from core.forms.join import VolunteerForm
from core.models import JoinLink, PendingToast, TournamentMembership
from core.people.availability import day_picks
from core.people.models import Person
from core.people.service import permission_role, referee_role
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.tests.volunteer_form_helpers import TICK, wishes
from core.views import join as join_views
from core.views.join import JoinView, join_link_context
from soccer.models import Referee
from tests.helpers import (
    decide_data,
    get_home,
    give_permission,
    held_keys,
    link_keys,
    make_caller,
    roles,
    switch_off_join_links,
)

pytestmark = pytest.mark.django_db

ENTRY_URL = reverse("core:join")
#: What someone who joins sends: their name, and the privacy notice confirmed.
GRACE = {"first_name": "Grace", "last_name": "Hopper", **TICK}
G_H = {**GRACE, "first_name": "G", "last_name": "H"}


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
def request_code(tournament):
    """A normal link (off auto-approve, the default): joining sends a request."""
    return JoinLink.create_for(tournament, label="Helpers Saturday").code


@pytest.fixture
def joiner(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


def _my_matches(tournament):
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


class TestEntryPage:
    def test_a_code_is_normalised_followed_or_refused_and_the_topbar_login_carries_no_next(
        self, client
    ):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        response = client.get(ENTRY_URL, {"code": " abcd-2345 "})
        assert response.status_code == 302
        assert response["Location"] == _join_url("ABCD2345")
        response = client.get(ENTRY_URL, {"code": "nope"})
        assert response.status_code == 200
        assert b"8 letters and digits" in response.content
        # Like /r/<token>/, join paths carry a secret, so they never ride in ``next``.
        html = response.content.decode()
        topbar = html[html.index('<header class="topbar"') : html.index("</header>")]
        assert f'href="{reverse("accounts:login")}"' in topbar
        assert "next=" not in topbar


class TestJoinPage:
    def test_the_page_is_for_a_signed_in_user_with_a_live_code(
        self, client, joiner, tournament, code
    ):
        """One scenario of the entry gates: anonymous callers log in first (with the login hint,
        the same for a valid and an unknown code), a lower-case code is made canonical, and a
        code that is unknown, malformed, archived or switched off is a 404."""
        client.logout()
        hint = b"Sign in or register to join a tournament as a referee."
        for url in (_join_url(code), _join_url("ZZZZZZZZ")):
            response = client.get(url)
            assert response.status_code == 302
            assert response["Location"] == f"{reverse('accounts:login')}?next={quote(url)}"
            assert hint in client.get(url, follow=True).content
        assert hint not in client.get(reverse("accounts:login"), {"next": "/t/x/"}).content
        client.force_login(joiner)
        assert client.get(_join_url(code.lower()))["Location"] == _join_url(code)

        def refused(url, state):
            response = client.get(url)
            assert response.status_code == 404, state
            assert b"join link isn" in response.content, state

        refused(_join_url("ZZZZZZZZ"), "unknown")
        refused(_join_url("0000"), "malformed")
        tournament.is_archived = True
        tournament.save(update_fields=["is_archived"])
        refused(_join_url(code), "archived")
        tournament.is_archived = False
        tournament.save(update_fields=["is_archived"])
        switch_off_join_links(tournament)
        refused(_join_url(code), "disabled")

    def test_a_host_joining_keeps_the_role_and_a_second_post_lands_on_my_matches(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """A tournament without leagues has no league field. A host who joins is a referee too,
        keeps the host role and gets no toast; a later GET or POST, and the second POST of a
        double click (which passes dispatch before the first commits), land on my matches."""
        TournamentMembershipFactory(tournament=tournament, user=joiner, role="host")
        form = client.get(_join_url(code)).context["form"]
        assert not form.fields["leagues"].queryset.exists()
        client.post(_join_url(code), GRACE)
        referee = Referee.objects.get(tournament=tournament, person__user=joiner)
        assert referee.league_eligibilities.count() == 0
        membership = TournamentMembership.objects.get(tournament=tournament, user=joiner)
        assert membership.role == TournamentMembership.Role.HOST
        assert not PendingToast.objects.exists()
        assert not referee.person.availability.exists()
        for method in ("get", "post"):
            response = getattr(client, method)(
                _join_url(code), {"first_name": "Again", "last_name": "Again"}
            )
            assert response["Location"] == _my_matches(tournament), method
        monkeypatch.setattr(JoinView, "existing_referee", None)
        response = client.post(_join_url(code), GRACE)
        assert response["Location"] == _my_matches(tournament)
        assert Referee.objects.filter(person__user=joiner).count() == 1

    def test_join_creates_referee_eligibility_membership_availability_and_toasts(
        self, client, joiner, tournament, code
    ):
        """The page names the tournament and prefills the names, asks for leagues (a named
        group, a foreign league is refused) and, posted, creates the referee with its league
        eligibility, the days they can help and a toast for the active hosts only."""
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        ir = LeagueFactory(
            tournament=tournament,
            abbrev="IR",
            name="Infrared",
            day_starts_at=datetime.time(8),
            day_ends_at=datetime.time(12),
        )
        TeamFactory(league=ir)
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        TournamentMembershipFactory(
            tournament=tournament, role="host", user=UserFactory(is_active=False)
        )
        give_permission(UserFactory(), tournament, "soccer.inspector")
        html = client.get(_join_url(code)).content.decode()
        assert tournament.name in html
        assert 'value="Grace"' in html and 'value="Hopper"' in html
        # The checkbox says just the league; the heading already names the tournament.
        assert '<label class="form-check-label" for="id_leagues_0">Infrared</label>' in html
        # /join/ is not a tournament page: no nav counts or links that only members get.
        start = html.index('<aside class="sidebar"')
        sidebar = html[start : html.index("</aside>", start)]
        assert f'<div class="side-section">{tournament.name}</div>' not in sidebar
        assert '<span class="count">' not in sidebar

        response = client.post(_join_url(code), GRACE)
        assert response.status_code == 200
        assert "leagues" in response.context["form"].errors
        html = response.content.decode()
        # The checkboxes are a named group, and the error has an id of its own.
        assert '<legend class="form-label">Leagues you can referee</legend>' in html
        assert 'for=""' not in html
        assert 'aria-describedby="id_leagues_errors"' in html
        assert '<span id="id_leagues_errors"' in html
        response = client.post(_join_url(code), {**GRACE, "leagues": [LeagueFactory().pk]})
        assert "leagues" in response.context["form"].errors
        assert not Referee.objects.exists()

        days = [tournament.start_date + datetime.timedelta(days=n) for n in range(2)]
        response = client.post(
            _join_url(code),
            {**GRACE, "leagues": [ir.pk], "available_days": [d.isoformat() for d in days]},
        )
        assert response.status_code == 302
        assert response["Location"] == _my_matches(tournament)
        referee = Referee.objects.get(tournament=tournament, person__user=joiner)
        person = referee.person
        assert (person.first_name, person.last_name, referee.active) == ("Grace", "Hopper", True)
        assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [ir.pk]
        toasts = PendingToast.objects.all()
        assert [t.recipient for t in toasts] == [host]
        assert toasts[0].text == f"Grace Hopper joined {tournament.name} as a referee."
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        windows = person.availability.order_by("starts_at")
        # A whole day runs over the tournament's and the leagues' hours (8-17).
        assert [(w.starts_at.astimezone(tz), w.ends_at.astimezone(tz)) for w in windows] == [
            (
                datetime.datetime.combine(day, datetime.time(8), tzinfo=tz),
                datetime.datetime.combine(day, datetime.time(17), tzinfo=tz),
            )
            for day in days
        ]
        # The private tournament is now visible to the new referee.
        assert client.get(_my_matches(tournament)).status_code == 200
        # The host sees the toast as information, not as an error.
        client.force_login(host)
        html = get_home(client).content.decode()
        assert '<div class="alert alert-info"' in html
        assert f"Grace Hopper joined {tournament.name} as a referee." in html
        assert "alert-danger" not in html

    def test_a_failure_inside_the_join_rolls_everything_back(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """The referee is part of the join transaction. Any integrity error (e.g. a league
        deleted mid-join) is raised, not passed off as a double submit: the join rolled back, so
        my-matches would 404."""
        for error in (
            RuntimeError("boom"),
            IntegrityError("soccer_refereeleagueelig_ref_league_uniq"),
        ):

            def fail(referee, error=error):
                raise error

            monkeypatch.setattr("soccer.referees.experience.fill_level_if_blank", fail)
            with pytest.raises(type(error)):
                client.post(_join_url(code), GRACE)
            assert not Referee.objects.exists(), error
            assert not TournamentMembership.objects.filter(user=joiner).exists(), error


@pytest.mark.usefixtures("_freeze_ratelimit_window")
class TestRateLimit:
    def test_only_failed_lookups_count_per_ip(self, client, joiner, code, monkeypatch):
        """A smaller limit than the shipped one keeps this to a few requests."""
        assert join_views.MISS_RATE == "20/h"  # the shipped limit; the test scales it down
        monkeypatch.setattr(join_views, "MISS_RATE", "3/h")
        for _ in range(5):
            assert client.get(_join_url(code)).status_code == 200
        for _ in range(3):
            assert client.get(_join_url("ZZZZZZZZ")).status_code == 404
        response = client.get(_join_url("ZZZZZZZZ"))
        assert response.status_code == 429
        assert b"Too many attempts" in response.content
        # Once limited, even a valid code waits: guessing must not be able to confirm a hit.
        assert client.get(_join_url(code)).status_code == 429
        # The limit is per IP.
        assert client.get(_join_url(code), REMOTE_ADDR="198.51.100.2").status_code == 200


class TestJoinLinkActions:
    def _create(self, tournament):
        return reverse("tournament:join_link_create", kwargs={"slug": tournament.slug})

    def _url(self, tournament, link):
        return reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )

    def test_create_links_with_preset_roles(self, client_for, tournament):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        client, url = client_for("host"), self._create(tournament)
        response = client.post(
            url,
            {"action": "create", "label": "Referees", "roles": ["referee"], "roles_shown": "1"},
        )
        assert response["Location"] == reverse(
            "tournament:join_links", kwargs={"slug": tournament.slug}
        )
        client.post(url, {"action": "create", "label": "Helpers Saturday"})
        client.post(url, {"action": "create", "label": "  "})  # a link needs a label
        # host is never a preset role, crafted keys are dropped; auto-approve only when ticked
        client.post(
            url,
            {
                "action": "create",
                "label": "X",
                "roles": ["host", "nonsense", "referee"],
                "auto_approve": "on",
            },
        )
        referees, helpers, crafted = tournament.join_links.order_by("id")
        assert (referees.label, list(referees.roles.all())) == (
            "Referees",
            [referee_role(tournament)],
        )
        assert referees.gives_referee and not helpers.gives_referee
        assert (helpers.label, link_keys(helpers)) == ("Helpers Saturday", [])
        assert not referees.auto_approve and not helpers.auto_approve  # off by default
        assert referees.code != helpers.code
        assert referees.created_by is not None
        assert list(crafted.roles.all()) == [referee_role(tournament)]
        assert crafted.auto_approve is True

    def test_save_and_switch_a_link(self, client_for, tournament):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        host = client_for("host")
        link = JoinLink.create_for(tournament, label="Old", auto_approve=True)
        other = JoinLink.create_for(tournament)
        url = self._url(tournament, link)
        host.post(url, {"action": "save", "label": "New", "roles": ["referee"]})
        link.refresh_from_db()
        assert (link.label, list(link.roles.all()), link.auto_approve) == (
            "New",
            [referee_role(tournament)],
            False,
        )
        host.post(url, {"action": "save", "label": "Newer"})  # no tick list: roles stay
        link.refresh_from_db()
        assert (link.label, list(link.roles.all())) == ("Newer", [referee_role(tournament)])
        host.post(url, {"action": "disable"})
        link.refresh_from_db()
        other.refresh_from_db()
        assert link.active is False and other.active  # the other link is untouched
        host.post(url, {"action": "enable"})
        link.refresh_from_db()
        assert link.active
        host.post(url, {"action": "explode"})
        link.refresh_from_db()
        assert link.active and link.code, "an unknown action changes nothing"
        first = link.code
        host.post(url, {"action": "rotate"})
        link.refresh_from_db()
        assert link.code == first and link.revoked_at is None  # no such action any more
        host.post(url, {"action": "recreate"})
        link.refresh_from_db()
        assert link.active and link.code != first  # New code works on an active link too
        first = link.code
        host.post(url, {"action": "deactivate"})
        link.refresh_from_db()
        assert link.active is False and link.revoked_at is not None and link.code == first
        host.post(url, {"action": "enable"})
        link.refresh_from_db()
        assert link.active is False  # Turn on does not undo a deactivation
        host.post(url, {"action": "recreate"})
        link.refresh_from_db()
        assert link.active and link.revoked_at is None and link.code != first
        foreign = JoinLink.create_for(TournamentFactory())
        response = host.post(self._url(tournament, foreign), {"action": "disable"})
        assert response.status_code == 404
        foreign.refresh_from_db()
        assert foreign.active


class TestJoinThroughALink:
    """R16: a link sends a request unless the host marked it auto-approve."""

    def test_a_request_waits_is_made_once_and_stops_when_the_link_is_deactivated(
        self, client, joiner, tournament, request_code, monkeypatch
    ):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        # The second POST of a double click passes dispatch before the first commits, and
        # carries the token of the page before the first POST saved.
        token = client.get(_join_url(request_code)).context["form"]["token"].value()
        data = {**GRACE, "leagues": [ir.pk], "token": token}
        response = client.post(_join_url(request_code), data)
        assert response["Location"] == _join_url(request_code)
        assert not Referee.objects.filter(person__user=joiner).exists()
        assert not held_keys(tournament, joiner)
        req = Person.objects.get(user=joiner)
        assert req.status == Person.Status.APPLIED
        assert req.join_link.label == "Helpers Saturday"
        assert [t.recipient for t in PendingToast.objects.all()] == [host]
        page = client.get(_join_url(request_code))
        assert page.status_code == 200 and b"on the wait list" in page.content
        client.post(_join_url(request_code), data)
        assert Person.objects.filter(user=joiner).count() == 1, "a second request while pending"
        monkeypatch.setattr(JoinView, "pending_request", None)
        response = client.post(_join_url(request_code), data)
        assert response.status_code == 302
        assert response["Location"] == _join_url(request_code)
        assert Person.objects.filter(user=joiner).count() == 1, "a racing double submit"
        tournament.join_links.get().deactivate()
        assert client.get(_join_url(request_code)).status_code == 404

    def test_a_host_approves_it_with_the_links_roles_preticked_and_can_and_want_apart(
        self, client, client_for, joiner, tournament, request_code
    ):
        """The request ranks wanted leagues first and keeps its can / want answers, which
        approval writes to the referee as they were given (R32)."""
        a = LeagueFactory(tournament=tournament, abbrev="AA")
        b = LeagueFactory(tournament=tournament, abbrev="BB")
        link = tournament.join_links.get()
        link.roles.set(roles(tournament, "soccer.inspector"))
        client.post(
            _join_url(request_code),
            {**G_H, "leagues": [a.pk], "wanted_leagues": [b.pk]},
        )
        req = Person.objects.get(user=joiner)
        assert [lg.abbrev for lg in req.wish_leagues()] == ["BB", "AA"]
        host = client_for("host")
        html = host.get(
            reverse("tournament:applications", kwargs={"slug": tournament.slug})
        ).content.decode()
        assert "via Helpers Saturday" in html
        ticked = re.findall(r'name="roles"[^>]* value="([^"]+)"[^>]*checked', html)
        # The link's roles, and the referee role of their first wish.
        assert sorted(ticked) == sorted(
            [
                str(permission_role(tournament, "soccer.inspector").pk),
                str(referee_role(tournament).pk),
            ]
        )
        host.post(
            reverse(
                "tournament:application_decide",
                kwargs={"slug": tournament.slug, "pk": req.pk},
            ),
            decide_data(req, "approve"),
        )
        assert held_keys(tournament, joiner) == {"soccer.inspector"}
        rows = {
            e.league.abbrev: e.wants
            for e in Referee.objects.get(person__user=joiner).league_eligibilities.all()
        }
        assert rows == {"AA": False, "BB": True}

    def test_an_approving_volunteer_cannot_give_more_than_they_hold(
        self, client_for, tournament, request_code
    ):
        """The approver's grant cap applies, whatever the link presets (Q11a, Ruling AW)."""
        link = tournament.join_links.get()
        link.roles.set([*roles(tournament, "rescue.judge"), referee_role(tournament)])
        joiner = UserFactory()
        req = make_applicant(
            tournament=tournament, user=joiner, first_name="G", last_name="H", join_link=link
        )
        approver = Client()
        approver.force_login(make_caller("soccer.inspector", tournament))
        approver.post(
            reverse(
                "tournament:application_decide",
                kwargs={"slug": tournament.slug, "pk": req.pk},
            ),
            decide_data(req, "approve"),
        )
        req.refresh_from_db()
        assert req.status == Person.Status.APPROVED
        assert not held_keys(tournament, joiner) & {"rescue.judge"}


class TestTheLinkOpensTheVolunteerForm:
    """A join link opens the volunteer form: its preset roles stand, so no wish is required."""

    def test_the_form_follows_the_kind_of_link(self, client, joiner, tournament, request_code, rf):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        keys = ("soccer.inspector", "soccer.committee")
        at_once = JoinLink.create_for(
            tournament, auto_approve=True, roles=[referee_role(tournament)]
        )
        named = JoinLink.create_for(tournament, auto_approve=True, roles=roles(tournament, *keys))
        waits = JoinLink.create_for(tournament, roles=roles(tournament, *keys))
        roleless = JoinLink.create_for(tournament, auto_approve=True)
        response = client.get(_join_url(at_once.code))
        form = response.context["form"]
        assert isinstance(form, VolunteerForm)
        assert "wish_roles" not in form.fields
        html = response.content.decode()
        assert 'name="available_days"' in html and 'name="tshirt_size"' in html
        assert f"<strong>{referee_role(tournament).name}</strong>" in html
        assert "wishes of your own" not in html
        assert "Join as referee" in html
        # An auto-approve link never gives a committee role, so neither the join page nor the
        # link list names one; a link that waits for approval still names what the joiner asks for.
        assert client.get(_join_url(named.code)).context["link_roles"] == [
            "Soccer: Robot inspector"
        ]
        assert join_link_context(rf.get("/"), waits)["roles"] == [
            "Soccer committee",
            "Soccer: Robot inspector",
        ]
        # The notice script loads once and before the card scripts.
        assert html.count("js/card_notice.js") == 1
        assert "js/review_counts.js" not in html or html.index("card_notice.js") < html.index(
            "review_counts.js"
        )
        # no preset roles means approval is still required
        roleless_html = client.get(_join_url(roleless.code)).content.decode()
        assert "Send request" in roleless_html
        assert "Join as referee" not in roleless_html
        form = client.get(_join_url(request_code)).context["form"]
        assert "wish_roles" in form.fields and not form.fields["wish_roles"].required

    def test_wishes_and_details_are_stored(self, client, joiner, tournament, request_code):
        runner = RoleFactory(tournament=tournament, name="Runner")
        day = tournament.start_date.isoformat()
        client.post(
            _join_url(request_code),
            {
                **G_H,
                **wishes(runner),
                "tshirt_size": "m",
                "available_days": [day],
                "application_note": "Weekends",
            },
        )
        person = Person.objects.get(user=joiner)
        assert person.preferred_roles[0] == {"rank": 1, "role_name": "Runner", "league": None}
        assert person.tshirt_size == "m"
        assert [d.isoformat() for d in day_picks(person)] == [day]
        assert person.application_note == "Weekends"

    def test_a_referee_wish_stays_one_with_its_league_and_the_card_asks_for_one(
        self, client, joiner, tournament
    ):
        """A link that does not enlist referees (a plain one, as a Rescue or OnStage link is)
        still offers the Soccer referee wish, as the volunteer page does: ticked, it stays the
        offer to referee, with the referee card's answers asked."""
        link = JoinLink.create_for(tournament, label="Rescue volunteers")
        assert not link.enlists_referee
        league = LeagueFactory(tournament=tournament, abbrev="AA", league_type="soccer")
        referee = referee_role(tournament)
        response = client.post(_join_url(link.code), {**G_H, f"wish_roles_{referee.pk}": "1"})
        assert response.status_code == 200
        assert "leagues" in response.context["form"].errors
        response = client.post(
            _join_url(link.code),
            {**G_H, f"wish_roles_{referee.pk}": "1", "leagues": [league.pk]},
        )
        assert response.status_code == 302, response.context["form"].errors
        person = Person.objects.get(user=joiner)
        assert person.offers_to_referee
        assert [wish["league"] for wish in person.preferred_roles] == [league.name]
        assert not any(wish["role_name"] == "Volunteer" for wish in person.preferred_roles)

    def test_an_approved_person_who_wishes_the_referee_keeps_it_as_a_referee_wish(
        self, client, joiner, tournament
    ):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        link = JoinLink.create_for(tournament, label="Rescue volunteers")
        league = LeagueFactory(tournament=tournament, abbrev="AA", league_type="soccer")
        person = make_applicant(
            tournament=tournament, user=joiner, status="approved", referee=False
        )
        response = client.post(
            _join_url(link.code),
            {
                **G_H,
                f"wish_roles_{referee_role(tournament).pk}": "1",
                "leagues": [league.pk],
            },
        )
        assert response.status_code == 302, response.context["form"].errors
        person.refresh_from_db()
        assert person.offers_to_referee
        assert [w["role_name"] for w in person.preferred_roles].count("Volunteer") == 0
        assert any(w["league"] == league.name for w in person.preferred_roles)


class TestAutoApproveLink:
    def test_joining_is_at_once_with_the_preset_roles_never_a_committee_role(
        self, client, joiner, tournament
    ):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        a = LeagueFactory(tournament=tournament, abbrev="AA")
        b = LeagueFactory(tournament=tournament, abbrev="BB")
        c = LeagueFactory(tournament=tournament, abbrev="CC")
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        link = JoinLink.create_for(
            tournament,
            label="Trusted",
            auto_approve=True,
            roles=[referee_role(tournament), *roles(tournament, "soccer.committee")],
            created_by=host,
        )
        response = client.post(
            _join_url(link.code),
            {
                **G_H,
                "leagues": [a.pk, b.pk],
                "wanted_leagues": [b.pk, c.pk],  # wanting c also means being able to
            },
        )
        assert response["Location"] == _my_matches(tournament)
        referee = Referee.objects.get(tournament=tournament, person__user=joiner)
        assert held_keys(tournament, joiner) == set()
        req = Person.objects.get(user=joiner)
        assert req.status == Person.Status.APPROVED and req.join_link == link
        rows = {e.league.abbrev: e.wants for e in referee.league_eligibilities.all()}
        assert rows == {"AA": False, "BB": True, "CC": True}

    def test_an_application_waiting_by_the_time_of_the_lock_stays_waiting(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """The page checked before the application was sent or held: under the lock the link
        still leaves it to its deciders."""
        lock = join_views.lock_tournament
        for status in (Person.Status.APPLIED, Person.Status.HELD):
            user = UserFactory(first_name="Grace", last_name="Hopper")
            client.force_login(user)

            def sent_meanwhile(pk, user=user, status=status):
                make_applicant(tournament=tournament, user=user, status=status)
                return lock(pk)

            monkeypatch.setattr(join_views, "lock_tournament", sent_meanwhile)
            response = client.post(_join_url(code), GRACE)
            assert response["Location"] == _join_url(code), status
            assert Person.objects.get(user=user).status == status
            assert not Referee.objects.filter(person__user=user).exists()
