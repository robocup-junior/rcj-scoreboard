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

from core.forms.join import VolunteerForm
from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose
from core.models import JoinLink, PendingToast, TournamentMembership
from core.people.availability import day_picks
from core.people.models import Person, Role
from core.people.service import referee_role
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.views import join as join_views
from core.views.join import JoinView, join_link_context
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import get_home, give_permission, held_keys, link_keys, roles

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


def _switch_off(tournament):
    for link in tournament.join_links.all():
        link.active = False
        link.save()


@pytest.fixture
def code(tournament):
    """An auto-approve link for the (private) ``tournament``: the old join code. It needs a role:
    a link without roles always waits for approval."""
    link = JoinLink.create_for(tournament, auto_approve=True, roles=[referee_role(tournament)])
    return link.code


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


class TestJoinPage:
    def test_anonymous_callers_log_in_first_with_next(self, client, code):
        for url in (_join_url(code), _join_url("ZZZZZZZZ")):
            response = client.get(url)
            assert response.status_code == 302
            assert response["Location"] == f"{reverse('accounts:login')}?next={quote(url)}"

    def test_the_login_page_says_why_a_qr_scanner_is_signing_in(self, client, code):
        hint = b"Sign in or register to join a tournament as a referee."
        # The same words for a valid and an unknown code: the hint reveals nothing.
        for url in (_join_url(code), _join_url("ZZZZZZZZ")):
            assert hint in client.get(url, follow=True).content
        assert hint not in client.get(reverse("accounts:login"), {"next": "/t/x/"}).content
        assert hint not in client.get(reverse("accounts:login")).content

    def test_lowercase_code_redirects_to_the_canonical_url(self, client, joiner, code):
        response = client.get(_join_url(code.lower()))
        assert response["Location"] == _join_url(code)

    def test_invalid_codes_are_refused(self, client, joiner, tournament, code):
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
        _switch_off(tournament)
        refused(_join_url(code), "disabled")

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
        give_permission(UserFactory(), tournament, "soccer.inspector")
        response = client.post(
            _join_url(code), {"first_name": "Grace", "last_name": "Hopper", "leagues": [ir.pk]}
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
        # The private tournament is now visible to the new referee.
        assert client.get(_my_matches(tournament)).status_code == 200

    def test_the_hosts_join_toast_renders_as_info_not_error(self, client, joiner, tournament, code):
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        client.force_login(host)
        html = get_home(client).content.decode()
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
        assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()
        membership = TournamentMembership.objects.get(tournament=tournament, user=joiner)
        assert membership.role == TournamentMembership.Role.HOST
        assert not PendingToast.objects.exists()

    def test_join_stores_the_days_they_can_help_as_the_persons_availability(
        self, client, joiner, tournament, code
    ):
        tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
        tournament.save(update_fields=["day_starts_at", "day_ends_at"])
        early = LeagueFactory(
            tournament=tournament, day_starts_at=datetime.time(8), day_ends_at=datetime.time(12)
        )
        days = [tournament.start_date + datetime.timedelta(days=n) for n in range(2)]
        client.post(
            _join_url(code),
            {
                "first_name": "Grace",
                "last_name": "Hopper",
                "leagues": [early.pk],
                "available_days": [day.isoformat() for day in days],
            },
        )
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        windows = Referee.objects.get(person__user=joiner).person.availability.order_by("starts_at")
        # A whole day runs over the tournament's and the leagues' hours (8-17).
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
        assert not Referee.objects.get(person__user=joiner).person.availability.exists()

    def test_the_referee_is_part_of_the_join_transaction(
        self, client, joiner, tournament, code, monkeypatch
    ):
        def fail(referee):
            raise RuntimeError("boom")

        monkeypatch.setattr("soccer.referees.experience.fill_level_if_blank", fail)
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
        assert '<legend class="form-label">Leagues you can referee</legend>' in html
        assert 'for=""' not in html
        assert 'aria-describedby="id_leagues_errors"' in html
        assert '<span id="id_leagues_errors"' in html

    def test_no_league_field_without_leagues(self, client, joiner, tournament, code):
        response = client.get(_join_url(code))
        assert not response.context["form"].fields["leagues"].queryset.exists()
        client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert Referee.objects.get(person__user=joiner).league_eligibilities.count() == 0

    def test_a_foreign_league_is_rejected(self, client, joiner, tournament, code):
        LeagueFactory(tournament=tournament)
        foreign = LeagueFactory()
        response = client.post(
            _join_url(code),
            {"first_name": "Grace", "last_name": "Hopper", "leagues": [foreign.pk]},
        )
        assert "leagues" in response.context["form"].errors
        assert not Referee.objects.exists()

    def test_an_already_linked_user_goes_to_my_matches(self, client, joiner, tournament, code):
        RefereeFactory(tournament=tournament, person__user=joiner)
        for method in ("get", "post"):
            response = getattr(client, method)(
                _join_url(code), {"first_name": "Again", "last_name": "Again"}
            )
            assert response["Location"] == _my_matches(tournament), method
        assert Referee.objects.filter(person__user=joiner).count() == 1

    def test_a_double_submit_lands_on_my_matches(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """The second POST of a double click passes dispatch before the first commits."""
        RefereeFactory(tournament=tournament, person__user=joiner)
        monkeypatch.setattr(JoinView, "existing_referee", None)
        response = client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert response["Location"] == _my_matches(tournament)
        assert Referee.objects.filter(person__user=joiner).count() == 1

    def test_any_other_integrity_error_is_not_passed_off_as_a_double_submit(
        self, client, joiner, tournament, code, monkeypatch
    ):
        """E.g. a league deleted mid-join: the join rolled back, so my-matches would 404."""

        def clash(referee):
            raise IntegrityError("soccer_refereeleagueelig_ref_league_uniq")

        monkeypatch.setattr("soccer.referees.experience.fill_level_if_blank", clash)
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


class TestJoinLinkActions:
    def _create(self, tournament):
        return reverse("tournament:join_link_create", kwargs={"slug": tournament.slug})

    def _url(self, tournament, link):
        return reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )

    def test_create_several_links_with_preset_roles(self, client_for, tournament):
        client, url = client_for("host"), self._create(tournament)
        response = client.post(
            url,
            {
                "action": "create",
                "label": "Referees",
                "roles": ["referee"],
                "roles_shown": "1",
            },
        )
        assert response["Location"] == reverse(
            "tournament:join_links", kwargs={"slug": tournament.slug}
        )
        client.post(url, {"action": "create", "label": "Helpers Saturday"})
        referees, helpers = tournament.join_links.order_by("id")
        assert (referees.label, list(referees.roles.all())) == (
            "Referees",
            [referee_role(tournament)],
        )
        assert referees.gives_referee and not helpers.gives_referee
        assert (helpers.label, link_keys(helpers)) == ("Helpers Saturday", [])
        assert not referees.auto_approve and not helpers.auto_approve  # off by default
        assert referees.code != helpers.code
        assert referees.created_by is not None

    def test_a_link_needs_a_label(self, client_for, tournament):
        client_for("host").post(self._create(tournament), {"action": "create", "label": "  "})
        assert not tournament.join_links.exists()

    def test_host_is_never_a_preset_role_and_crafted_keys_are_dropped(self, client_for, tournament):
        client_for("host").post(
            self._create(tournament),
            {"action": "create", "label": "X", "roles": ["host", "nonsense", "referee"]},
        )
        assert list(tournament.join_links.get().roles.all()) == [referee_role(tournament)]

    def test_auto_approve_is_only_set_when_ticked(self, client_for, tournament):
        client_for("host").post(
            self._create(tournament), {"action": "create", "label": "X", "auto_approve": "on"}
        )
        assert tournament.join_links.get().auto_approve is True

    def test_save_changes_label_roles_and_approval(self, client_for, tournament):
        link = JoinLink.create_for(tournament, label="Old", auto_approve=True)
        client_for("host").post(
            self._url(tournament, link),
            {"action": "save", "label": "New", "roles": ["referee"]},
        )
        link.refresh_from_db()
        assert (link.label, list(link.roles.all()), link.auto_approve) == (
            "New",
            [referee_role(tournament)],
            False,
        )

    def test_save_without_a_tick_list_keeps_the_preset_roles(self, client_for, tournament):
        link = JoinLink.create_for(tournament, roles=[referee_role(tournament)])
        client_for("host").post(self._url(tournament, link), {"action": "save", "label": "New"})
        link.refresh_from_db()
        assert (link.label, list(link.roles.all())) == ("New", [referee_role(tournament)])

    def test_disable_enable(self, client_for, tournament):
        client = client_for("host")
        link = JoinLink.create_for(tournament)
        other = JoinLink.create_for(tournament)
        url = self._url(tournament, link)
        client.post(url, {"action": "disable"})
        link.refresh_from_db()
        assert link.active is False
        other.refresh_from_db()
        assert other.active  # the other link is untouched
        client.post(url, {"action": "enable"})
        link.refresh_from_db()
        assert link.active

    def test_new_code_is_gone_and_deactivate_then_create_new_code_replaces_it(
        self, client_for, tournament
    ):
        host = client_for("host")
        link = JoinLink.create_for(tournament, roles=[referee_role(tournament)], auto_approve=True)
        url, first = self._url(tournament, link), link.code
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

    def test_unknown_action_changes_nothing(self, client_for, tournament):
        link = JoinLink.create_for(tournament)
        client_for("host").post(self._url(tournament, link), {"action": "explode"})
        link.refresh_from_db()
        assert link.active and link.code

    def test_another_tournaments_link_is_a_404(self, client_for, tournament):
        foreign = JoinLink.create_for(TournamentFactory())
        response = client_for("host").post(self._url(tournament, foreign), {"action": "disable"})
        assert response.status_code == 404
        foreign.refresh_from_db()
        assert foreign.active


class TestJoinThroughALink:
    """R16: a link sends a request unless the host marked it auto-approve."""

    def test_joining_sends_a_request_and_grants_nothing(
        self, client, joiner, tournament, request_code, mailoutbox
    ):
        ir = LeagueFactory(tournament=tournament, abbrev="IR")
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        response = client.post(
            _join_url(request_code),
            {"first_name": "Grace", "last_name": "Hopper", "leagues": [ir.pk]},
        )
        assert response["Location"] == _join_url(request_code)
        assert not Referee.objects.filter(person__user=joiner).exists()
        assert not held_keys(tournament, joiner)
        req = Person.objects.get(user=joiner)
        assert req.status == Person.Status.APPLIED
        assert req.join_link.label == "Helpers Saturday"
        assert [t.recipient for t in PendingToast.objects.all()] == [host]
        # The applicant gets the "application received" text, as from the volunteer form.
        [received] = OutboundEmail.objects.filter(tournament=tournament)
        assert Purpose.APPLICATION_RECEIVED in received.types
        assert [m.to for m in mailoutbox] == [[joiner.email]]
        page = client.get(_join_url(request_code))
        assert page.status_code == 200 and b"on the wait list" in page.content

    def test_a_second_request_while_pending_is_not_made(
        self, client, joiner, tournament, request_code
    ):
        client.post(_join_url(request_code), {"first_name": "G", "last_name": "H"})
        client.post(_join_url(request_code), {"first_name": "G", "last_name": "H"})
        assert Person.objects.filter(user=joiner).count() == 1

    def test_a_host_approves_it_with_the_links_roles_preticked(
        self, client_for, tournament, request_code
    ):
        link = tournament.join_links.get()
        link.roles.set(roles(tournament, "soccer.inspector"))
        joiner = UserFactory()
        req = make_applicant(
            tournament=tournament, user=joiner, first_name="G", last_name="H", join_link=link
        )
        host = client_for("host")
        html = host.get(
            reverse("tournament:applications", kwargs={"slug": tournament.slug})
        ).content.decode()
        assert "via Helpers Saturday" in html
        import re

        from core.people.service import permission_role, referee_role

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
            {"decision": "approve"},
        )
        assert held_keys(tournament, joiner) == {"soccer.inspector"}
        assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()

    def test_an_approving_volunteer_cannot_give_more_than_they_hold(
        self, client_for, tournament, request_code
    ):
        """The approver's grant cap applies, whatever the link presets (Q11a, Ruling AW)."""
        from django.test import Client

        from tests.helpers import make_caller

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
            {"decision": "approve"},
        )
        req.refresh_from_db()
        assert req.status == Person.Status.APPROVED
        assert not held_keys(tournament, joiner) & {"rescue.judge"}

    def test_a_deactivated_link_stops_working(self, client, joiner, tournament, request_code):
        tournament.join_links.get().deactivate()
        assert client.get(_join_url(request_code)).status_code == 404


class TestTheLinkOpensTheVolunteerForm:
    """A join link opens the volunteer form: its preset roles stand, so no wish is required."""

    def test_a_link_that_approves_at_once_names_its_roles_and_asks_no_wishes(
        self, client, joiner, tournament
    ):
        link = JoinLink.create_for(tournament, auto_approve=True, roles=[referee_role(tournament)])
        response = client.get(_join_url(link.code))
        form = response.context["form"]
        assert isinstance(form, VolunteerForm)
        assert "wish_roles" not in form.fields
        html = response.content.decode()
        assert 'name="available_days"' in html and 'name="tshirt_size"' in html
        role = referee_role(tournament)
        assert f"<strong>{role.name}</strong>" in html
        assert "wishes of your own" not in html

    def test_a_waiting_link_asks_for_optional_wishes(
        self, client, joiner, tournament, request_code
    ):
        form = client.get(_join_url(request_code)).context["form"]
        assert "wish_roles" in form.fields and not form.fields["wish_roles"].required

    def test_wishes_and_details_are_stored(self, client, joiner, tournament, request_code):
        runner = RoleFactory(tournament=tournament, name="Runner")
        day = tournament.start_date.isoformat()
        client.post(
            _join_url(request_code),
            {
                "first_name": "G",
                "last_name": "H",
                f"wish_roles_{runner.pk}": "1",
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


class TestRefereeWishOnALinkWithoutTheReferee:
    """A link that does not enlist referees (here a plain one, as a Rescue or OnStage link is)
    still offers the Soccer referee wish, as the volunteer page does: ticked, it stays the offer
    to referee, with the referee card's answers asked."""

    @pytest.fixture
    def rescue_code(self, tournament):
        link = JoinLink.create_for(tournament, label="Rescue volunteers")
        assert not link.enlists_referee
        return link.code

    def test_the_wish_stays_a_referee_wish_with_its_league(
        self, client, joiner, tournament, rescue_code
    ):
        league = LeagueFactory(tournament=tournament, abbrev="AA", league_type="soccer")
        referee = referee_role(tournament)
        response = client.post(
            _join_url(rescue_code),
            {
                "first_name": "G",
                "last_name": "H",
                f"wish_roles_{referee.pk}": "1",
                "leagues": [league.pk],
            },
        )
        assert response.status_code == 302, response.context["form"].errors
        person = Person.objects.get(user=joiner)
        assert person.offers_to_referee
        assert [wish["league"] for wish in person.preferred_roles] == [league.name]
        assert not any(wish["role_name"] == "Volunteer" for wish in person.preferred_roles)

    def test_the_card_asks_for_a_league_as_on_the_volunteer_page(
        self, client, joiner, tournament, rescue_code
    ):
        LeagueFactory(tournament=tournament, abbrev="AA", league_type="soccer")
        referee = referee_role(tournament)
        response = client.post(
            _join_url(rescue_code),
            {"first_name": "G", "last_name": "H", f"wish_roles_{referee.pk}": "1"},
        )
        assert response.status_code == 200
        assert "leagues" in response.context["form"].errors


class TestAutoApproveLink:
    def test_joining_is_at_once_with_the_preset_roles(self, client, joiner, tournament):
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        link = JoinLink.create_for(
            tournament,
            label="Trusted",
            auto_approve=True,
            roles=[referee_role(tournament)],
            created_by=host,
        )
        response = client.post(_join_url(link.code), {"first_name": "Grace", "last_name": "Hopper"})
        assert response["Location"] == _my_matches(tournament)
        assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()
        assert held_keys(tournament, joiner) == set()
        req = Person.objects.get(user=joiner)
        assert req.status == Person.Status.APPROVED and req.join_link == link

    @pytest.mark.parametrize("status", [Person.Status.APPLIED, Person.Status.HELD])
    def test_an_application_waiting_by_the_time_of_the_lock_stays_waiting(
        self, client, joiner, tournament, code, monkeypatch, status
    ):
        """The page checked before the application was sent or held: under the lock the link
        still leaves it to its deciders."""
        lock = join_views.lock_tournament

        def sent_meanwhile(pk):
            make_applicant(tournament=tournament, user=joiner, status=status)
            return lock(pk)

        monkeypatch.setattr(join_views, "lock_tournament", sent_meanwhile)
        response = client.post(_join_url(code), {"first_name": "Grace", "last_name": "Hopper"})
        assert response["Location"] == _join_url(code)
        assert Person.objects.get(user=joiner).status == status
        assert not Referee.objects.filter(person__user=joiner).exists()

    def test_form_reflects_effective_auto_approval(self, client, joiner, tournament):
        assert JoinLink.create_for(tournament).auto_approve is False
        roleless_link = JoinLink.create_for(tournament, auto_approve=True)
        roleless_html = client.get(_join_url(roleless_link.code)).content.decode()
        assert "Send request" in roleless_html  # no preset roles means approval is still required
        assert "Join as referee" not in roleless_html
        link = JoinLink.create_for(tournament, auto_approve=True, roles=[referee_role(tournament)])
        assert "Join as referee" in client.get(_join_url(link.code)).content.decode()


class TestCanVersusWant:
    """R32: the join form separates "can referee" from "want to referee" per league."""

    def test_can_only_and_wanted_leagues_are_stored(self, client, joiner, tournament, code):
        a = LeagueFactory(tournament=tournament, abbrev="AA")
        b = LeagueFactory(tournament=tournament, abbrev="BB")
        c = LeagueFactory(tournament=tournament, abbrev="CC")
        client.post(
            _join_url(code),
            {
                "first_name": "G",
                "last_name": "H",
                "leagues": [a.pk, b.pk],
                "wanted_leagues": [b.pk, c.pk],  # wanting c also means being able to
            },
        )
        rows = {
            e.league.abbrev: e.wants
            for e in Referee.objects.get(person__user=joiner).league_eligibilities.all()
        }
        assert rows == {"AA": False, "BB": True, "CC": True}

    def test_a_request_ranks_wanted_leagues_first_and_approval_keeps_can_and_want_apart(
        self, client, client_for, joiner, tournament, request_code
    ):
        """The application ranks wanted leagues first and keeps its can / want answers, which
        approval writes to the referee as they were given (R32)."""
        a = LeagueFactory(tournament=tournament, abbrev="AA")
        b = LeagueFactory(tournament=tournament, abbrev="BB")
        client.post(
            _join_url(request_code),
            {"first_name": "G", "last_name": "H", "leagues": [a.pk], "wanted_leagues": [b.pk]},
        )
        req = Person.objects.get(user=joiner)
        assert [lg.abbrev for lg in req.wish_leagues()] == ["BB", "AA"]
        client_for("host").post(
            reverse(
                "tournament:application_decide",
                kwargs={"slug": tournament.slug, "pk": req.pk},
            ),
            {"decision": "approve"},
        )
        rows = {
            e.league.abbrev: e.wants
            for e in Referee.objects.get(person__user=joiner).league_eligibilities.all()
        }
        assert rows == {"AA": False, "BB": True}

    def test_ticking_neither_list_is_refused(self, client, joiner, tournament, code):
        LeagueFactory(tournament=tournament, abbrev="AA")
        response = client.post(_join_url(code), {"first_name": "G", "last_name": "H"})
        assert response.status_code == 200
        assert not Referee.objects.filter(person__user=joiner).exists()


QR_MARKER = 'class="join-qr-svg"'


class TestRefereePagePointsToJoinLinks:
    """Join links are edited on the People Join links page only; Referees has a line to it."""

    def _html(self, client, tournament):
        url = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    @pytest.mark.parametrize(
        ("role", "shown"),
        [
            ("host", True),
            ("region_admin", True),
            ("scorer", False),
        ],
    )
    def test_only_hosts_see_the_line(self, client_for, public_tournament, role, shown):
        html = " ".join(self._html(client_for(role), public_tournament).split())
        join_links_url = reverse("tournament:join_links", kwargs={"slug": public_tournament.slug})
        assert (f'<a href="{join_links_url}">People \u203a Join links</a>' in html) is shown

    def test_no_second_editor(self, client_for, tournament, code):
        html = self._html(client_for("host"), tournament)
        assert "People \u203a Join links" in html
        assert QR_MARKER not in html and code not in html
        assert 'value="create"' not in html and 'name="label"' not in html
        assert "data-copy-target" not in html


class TestDashboardInvite:
    """The "Invite people" card: each live join link as a QR code with the link and Copy, shown to
    those who can hand it out while the host shows the links to members."""

    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    def _volunteer(self, client, tournament, *, sport_role, status="approved"):
        """A volunteer with no staff permission: with a role of a sport (the kind that decides
        applications when the host allows it) or with a general role only."""
        from core.tests.factories import PersonFactory, RoleAssignmentFactory

        user = UserFactory()
        person = PersonFactory(tournament=tournament, user=user, status=status)
        league = LeagueFactory(tournament=tournament, abbrev="VQ") if sport_role else None
        RoleAssignmentFactory(
            person=person, role=RoleFactory(tournament=tournament, league=league, name="Helper")
        )
        client.force_login(user)
        return client

    @pytest.mark.parametrize(
        ("role", "shown"),
        [
            ("host", True),
            ("region_admin", True),
            ("soccer.committee", True),
            ("soccer.inspector", True),
            ("referee", True),
            ("reviewer_row", False),  # reviews Rescue documents: not a Soccer link
            ("viewer", False),
            ("anon", False),
        ],
    )
    def test_who_sees_it(self, client_for, public_tournament, code, role, shown):
        """``code`` is a Soccer referee link: Soccer people see it, Rescue people do not."""
        LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
        html = self._html(client_for(role), public_tournament)
        assert ("Invite people" in html) is shown
        assert (code in html) is shown

    def test_a_pending_sport_volunteer_and_a_pending_referee_see_no_card(
        self, client, public_tournament, code
    ):
        public_tournament.volunteers_may_decide_requests = True
        public_tournament.save()
        self._volunteer(client, public_tournament, sport_role=True, status="applied")
        assert "Invite people" not in self._html(client, public_tournament)
        user = UserFactory()
        RefereeFactory(tournament=public_tournament, person__user=user, person__status="applied")
        client.force_login(user)
        assert "Invite people" not in self._html(client, public_tournament)

    def test_a_deciding_volunteer_sees_only_their_sports_general_and_bare_links(
        self, client, public_tournament
    ):
        """The volunteer holds a role of Soccer (their league ``VQ``): they see the Soccer link,
        a link of no sport and a link without roles, never the Rescue link or the mixed one."""
        self._volunteer(client, public_tournament, sport_role=True)
        vq = public_tournament.leagues.get(abbrev="VQ")
        LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
        soccer = RoleFactory(tournament=public_tournament, league=vq, name="Mine")
        rescue = Role.objects.create(tournament=public_tournament, name="Maze", sport="rescue")
        general = Role.objects.create(tournament=public_tournament, name="Desk")
        links = {
            "soccer": JoinLink.create_for(public_tournament, label="Mine", roles=[soccer]),
            "rescue": JoinLink.create_for(public_tournament, label="Other", roles=[rescue]),
            "general": JoinLink.create_for(public_tournament, label="Desk", roles=[general]),
            "bare": JoinLink.create_for(public_tournament, label="Bare"),
            "mixed": JoinLink.create_for(public_tournament, label="Both", roles=[soccer, rescue]),
        }
        public_tournament.volunteers_may_decide_requests = False
        public_tournament.save()
        assert "Invite people" not in self._html(client, public_tournament)
        public_tournament.volunteers_may_decide_requests = True
        public_tournament.save()
        html = self._html(client, public_tournament)
        assert {name for name, link in links.items() if link.code in html} == {
            "soccer",
            "general",
            "bare",
        }

    def test_a_plain_volunteer_never_sees_it(self, client, public_tournament, code):
        public_tournament.volunteers_may_decide_requests = True
        public_tournament.save()
        self._volunteer(client, public_tournament, sport_role=False)
        html = self._html(client, public_tournament)
        assert "Invite people" not in html and code not in html

    def test_members_see_only_the_links_of_their_own_sports(self, client_for, public_tournament):
        """Organizers see every link. The rest see the links whose roles all belong to their
        sports, and links with no sport; a link mixing sports needs every one of them."""
        LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
        soccer = referee_role(public_tournament)
        rescue = Role.objects.create(tournament=public_tournament, name="Maze", sport="rescue")
        general = Role.objects.create(tournament=public_tournament, name="Desk")
        links = {
            "soccer": JoinLink.create_for(public_tournament, label="Soccer", roles=[soccer]),
            "rescue": JoinLink.create_for(public_tournament, label="Rescue", roles=[rescue]),
            "general": JoinLink.create_for(public_tournament, label="General", roles=[general]),
            "bare": JoinLink.create_for(public_tournament, label="Bare"),
            "soccer+general": JoinLink.create_for(
                public_tournament, label="SoccerPlus", roles=[soccer, general]
            ),
            "mixed": JoinLink.create_for(public_tournament, label="Mixed", roles=[soccer, rescue]),
        }

        def seen(role):
            html = self._html(client_for(role), public_tournament)
            return {name for name, link in links.items() if link.code in html}

        assert seen("host") == set(links)
        assert seen("referee") == {"soccer", "general", "bare", "soccer+general"}
        assert seen("soccer.committee") == {"soccer", "general", "bare", "soccer+general"}
        assert seen("reviewer_row") == {"rescue", "general", "bare"}
        # The results desk holds Soccer and Rescue: the mixed link too.
        assert seen("scorer") == set(links)
        # Nothing but sport-free links: a Rescue committee does not see the Soccer referee link.
        assert seen("rescue.committee") == {"rescue", "general", "bare"}

    def test_it_is_one_block_per_live_link_with_qr_link_and_copy_and_nothing_else(
        self, client_for, public_tournament, code
    ):
        second = JoinLink.create_for(public_tournament, label="Helpers")
        gone = JoinLink.create_for(public_tournament, label="Switched off")
        gone.active = False
        gone.save()
        html = self._html(client_for("host"), public_tournament)
        card = html.split('id="invite"', 1)[1].split("</details>", 1)[0]
        assert card.count(QR_MARKER) == 2  # the fixture's link and Helpers
        assert "Helpers" in card and "Switched off" not in card
        assert second.code in card and code in card  # the link is in the field below its QR
        assert card.count(" hidden>Copy</button>") == 2  # the script shows Copy
        assert html.count("js/copy_link.js") == 1
        # nothing but the links: no code line, roles or settings
        assert "Or enter the code" not in card and "Roles" not in card

    def test_hidden(self, client_for, tournament, code):
        referee = client_for("referee")
        tournament.show_join_link_to_members = False
        tournament.save()
        hidden = {"setting_off": self._html(referee, tournament)}
        hidden["setting_off_host"] = self._html(client_for("host"), tournament)
        tournament.show_join_link_to_members = True
        tournament.is_archived = True
        tournament.save()
        hidden["archived"] = self._html(referee, tournament)
        tournament.is_archived = False
        tournament.save()
        _switch_off(tournament)
        hidden["joining_off"] = self._html(referee, tournament)
        for state, html in hidden.items():
            assert "Invite people" not in html, state
            assert QR_MARKER not in html, state


def test_an_auto_approve_link_never_grants_a_committee_role(client, joiner, tournament):
    link = JoinLink.create_for(
        tournament,
        auto_approve=True,
        roles=[referee_role(tournament), *roles(tournament, "soccer.committee")],
    )
    client.post(_join_url(link.code), {"first_name": "Grace", "last_name": "Hopper"})
    assert held_keys(tournament, joiner) == set()
    assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()


def test_an_auto_approve_link_names_no_committee_role(client, joiner, tournament, rf):
    """It never gives one (above), so neither the join page nor the link list names one; a link
    that waits for approval still names what the joiner asks for."""
    keys = ("soccer.inspector", "soccer.committee")
    at_once = JoinLink.create_for(tournament, auto_approve=True, roles=roles(tournament, *keys))
    waits = JoinLink.create_for(tournament, roles=roles(tournament, *keys))

    page = client.get(_join_url(at_once.code))
    assert page.context["link_roles"] == ["Soccer: Robot inspector"]
    assert join_link_context(rf.get("/"), at_once)["roles"] == ["Soccer: Robot inspector"]
    assert join_link_context(rf.get("/"), waits)["roles"] == [
        "Soccer: League organizer",
        "Soccer: Robot inspector",
    ]


class TestApprovedPersonRefereeWishOnALinkWithoutTheReferee:
    def test_an_approved_person_who_wishes_the_referee_keeps_it_as_a_referee_wish(
        self, client, joiner, tournament
    ):
        link = JoinLink.create_for(tournament, label="Rescue volunteers")
        league = LeagueFactory(tournament=tournament, abbrev="AA", league_type="soccer")
        person = make_applicant(
            tournament=tournament, user=joiner, status="approved", referee=False
        )
        response = client.post(
            _join_url(link.code),
            {
                "first_name": "G",
                "last_name": "H",
                f"wish_roles_{referee_role(tournament).pk}": "1",
                "leagues": [league.pk],
            },
        )
        assert response.status_code == 302, response.context["form"].errors
        person.refresh_from_db()
        assert person.offers_to_referee
        assert [w["role_name"] for w in person.preferred_roles].count("Volunteer") == 0
        assert any(w["league"] == league.name for w in person.preferred_roles)


def test_every_application_page_loads_the_notice_script_before_the_card_scripts(
    client, joiner, tournament, code
):
    """An approve-at-once link has no roles card, but its review card still calls the script."""
    html = client.get(_join_url(code)).content.decode()
    assert html.count("js/card_notice.js") == 1
    assert "js/review_counts.js" not in html or html.index("card_notice.js") < html.index(
        "review_counts.js"
    )
