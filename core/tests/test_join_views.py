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
from core.models import JoinLink, PendingToast, TournamentMembership
from core.models_people import Person
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    make_applicant,
)
from core.views.join import JoinView, join_link_context
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import assert_access, give_permission, held_keys, link_keys, roles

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
    link = JoinLink.create_for(
        tournament, auto_approve=True, roles=roles(tournament, "soccer.scorekeeper")
    )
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
        hint = b"Sign in or register to join a tournament as a referee."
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
            _switch_off(tournament)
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
        give_permission(UserFactory(), tournament, "soccer.scorekeeper")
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
        assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()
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
        windows = Referee.objects.get(person__user=joiner).availability.order_by("starts_at")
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
        assert not Referee.objects.get(person__user=joiner).availability.exists()

    def test_availability_is_part_of_the_join_transaction(
        self, client, joiner, tournament, code, monkeypatch
    ):
        def fail(referee, leagues, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr("soccer.models.referee.fill_availability_from_time_window", fail)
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
        assert '<legend class="form-label">Can referee</legend>' in html
        assert 'for=""' not in html
        assert 'aria-describedby="id_leagues_errors"' in html
        assert '<span id="id_leagues_errors"' in html

    def test_no_league_field_without_leagues(self, client, joiner, tournament, code):
        response = client.get(_join_url(code))
        assert "leagues" not in response.context["form"].fields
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

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_an_already_linked_user_goes_to_my_matches(
        self, client, joiner, tournament, code, method
    ):
        RefereeFactory(tournament=tournament, person__user=joiner)
        response = getattr(client, method)(
            _join_url(code), {"first_name": "Again", "last_name": "Again"}
        )
        assert response["Location"] == _my_matches(tournament)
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

        def clash(referee, leagues, **kwargs):
            raise IntegrityError("soccer_refereeavail_ends_after_start")

        monkeypatch.setattr("soccer.models.referee.fill_availability_from_time_window", clash)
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

    def test_host_only_and_post_only(self, client_for, tournament):
        url = self._create(tournament)
        assert_access(
            client_for,
            url,
            method="post",
            data={"action": "create", "label": "Referees"},
            anon=404,
            viewer=403,
            referee=403,
            scorer=403,
            host=302,
            region_admin=302,
        )
        assert client_for("host").get(url).status_code == 405

    def test_create_several_links_with_preset_roles(self, client_for, tournament):
        client, url = client_for("host"), self._create(tournament)
        response = client.post(
            url,
            {
                "action": "create",
                "label": "Referees",
                "roles": ["soccer.scorekeeper"],
                "roles_shown": "1",
            },
        )
        assert response["Location"] == reverse(
            "tournament:referee_list", kwargs={"slug": tournament.slug}
        )
        client.post(url, {"action": "create", "label": "Helpers Saturday"})
        referees, helpers = tournament.join_links.order_by("id")
        assert (referees.label, link_keys(referees)) == ("Referees", ["soccer.scorekeeper"])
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
            {"action": "create", "label": "X", "roles": ["host", "nonsense", "soccer.scorekeeper"]},
        )
        assert link_keys(tournament.join_links.get()) == ["soccer.scorekeeper"]

    def test_auto_approve_is_only_set_when_ticked(self, client_for, tournament):
        client_for("host").post(
            self._create(tournament), {"action": "create", "label": "X", "auto_approve": "on"}
        )
        assert tournament.join_links.get().auto_approve is True

    def test_save_changes_label_roles_and_approval(self, client_for, tournament):
        link = JoinLink.create_for(tournament, label="Old", auto_approve=True)
        client_for("host").post(
            self._url(tournament, link),
            {"action": "save", "label": "New", "roles": ["soccer.scorekeeper"]},
        )
        link.refresh_from_db()
        assert (link.label, link_keys(link), link.auto_approve) == (
            "New",
            ["soccer.scorekeeper"],
            False,
        )

    def test_save_without_a_tick_list_keeps_the_preset_roles(self, client_for, tournament):
        link = JoinLink.create_for(tournament, roles=roles(tournament, "soccer.scorekeeper"))
        client_for("host").post(self._url(tournament, link), {"action": "save", "label": "New"})
        link.refresh_from_db()
        assert (link.label, link_keys(link)) == ("New", ["soccer.scorekeeper"])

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
        link = JoinLink.create_for(
            tournament, roles=roles(tournament, "soccer.scorekeeper"), auto_approve=True
        )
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

    def test_the_referee_page_lists_links_and_warns_about_auto_approve(
        self, client_for, tournament
    ):
        JoinLink.create_for(tournament, label="Helpers Saturday")
        html = (
            client_for("host")
            .get(reverse("tournament:referee_list", kwargs={"slug": tournament.slug}))
            .content.decode()
        )
        assert "Helpers Saturday" in html
        assert "Auto-approve (risky)" in html and "Risky, off by default" in html


class TestJoinThroughALink:
    """R16: a link sends a request unless the host marked it auto-approve."""

    def test_joining_sends_a_request_and_grants_nothing(
        self, client, joiner, tournament, request_code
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
        page = client.get(_join_url(request_code))
        assert page.status_code == 200 and b"on the wait list" in page.content

    def test_a_second_request_while_pending_is_not_made(
        self, client, joiner, tournament, request_code
    ):
        client.post(_join_url(request_code), {"first_name": "G", "last_name": "H"})
        client.post(_join_url(request_code), {"first_name": "G", "last_name": "H"})
        assert Person.objects.filter(user=joiner).count() == 1

    def test_the_form_says_a_request_is_sent(self, client, joiner, tournament, request_code):
        html = client.get(_join_url(request_code)).content.decode()
        assert "Send request" in html and "Helpers Saturday" in html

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

        from core.people import permission_role, referee_role

        ticked = re.findall(r'name="roles" id="[^"]*" value="([^"]+)" checked', html)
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
        assert held_keys(tournament, joiner) == {"soccer.inspector", "soccer.scorekeeper"}
        assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()

    def test_an_approving_referee_cannot_give_more_than_they_hold(
        self, client_for, tournament, request_code
    ):
        """The approver's grant cap applies, whatever the link presets (Q11a)."""
        link = tournament.join_links.get()
        link.roles.set(roles(tournament, "soccer.scorekeeper", "rescue.judge"))
        joiner = UserFactory()
        req = make_applicant(
            tournament=tournament, user=joiner, first_name="G", last_name="H", join_link=link
        )
        client_for("referee").post(
            reverse(
                "tournament:application_decide",
                kwargs={"slug": tournament.slug, "pk": req.pk},
            ),
            {"decision": "approve"},
        )
        req.refresh_from_db()
        assert req.status == Person.Status.APPROVED
        assert not held_keys(tournament, joiner) & {"soccer.scorekeeper", "rescue.judge"}

    def test_a_disabled_link_is_invalid(self, client, joiner, tournament, request_code):
        _switch_off(tournament)
        assert client.get(_join_url(request_code)).status_code == 404

    def test_a_deactivated_link_stops_working(self, client, joiner, tournament, request_code):
        tournament.join_links.get().deactivate()
        assert client.get(_join_url(request_code)).status_code == 404


class TestTheLinkOpensTheVolunteerForm:
    """A join link opens the volunteer form: its preset roles stand, so no wish is required."""

    def test_a_link_that_approves_at_once_names_its_roles_and_asks_no_wishes(
        self, client, joiner, tournament
    ):
        link = JoinLink.create_for(
            tournament, auto_approve=True, roles=roles(tournament, "soccer.scorekeeper")
        )
        response = client.get(_join_url(link.code))
        form = response.context["form"]
        assert isinstance(form, VolunteerForm)
        assert not {"wish_1", "wish_2", "wish_3"} & set(form.fields)
        html = response.content.decode()
        assert 'name="days_available"' in html and 'name="tshirt_size"' in html
        [role] = roles(tournament, "soccer.scorekeeper")
        assert f"<strong>{role.label}</strong>" in html
        assert "wishes of your own" not in html

    def test_a_waiting_link_asks_for_optional_wishes(
        self, client, joiner, tournament, request_code
    ):
        form = client.get(_join_url(request_code)).context["form"]
        assert "wish_1" in form.fields and not form.fields["wish_1"].required

    def test_wishes_and_details_are_stored(self, client, joiner, tournament, request_code):
        runner = RoleFactory(tournament=tournament, name="Runner")
        day = tournament.start_date.isoformat()
        client.post(
            _join_url(request_code),
            {
                "first_name": "G",
                "last_name": "H",
                "wish_1": runner.pk,
                "tshirt_size": "m",
                "days_available": [day],
                "application_note": "Weekends",
            },
        )
        person = Person.objects.get(user=joiner)
        assert person.preferred_roles[0] == {"rank": 1, "role_name": "Runner", "league": None}
        assert (person.tshirt_size, person.days_available) == ("m", [day])
        assert person.application_note == "Weekends"


class TestAutoApproveLink:
    def test_joining_is_at_once_with_the_preset_roles(self, client, joiner, tournament):
        host = TournamentMembershipFactory(tournament=tournament, role="host").user
        link = JoinLink.create_for(
            tournament,
            label="Trusted",
            auto_approve=True,
            roles=roles(tournament, "soccer.scorekeeper"),
            created_by=host,
        )
        response = client.post(_join_url(link.code), {"first_name": "Grace", "last_name": "Hopper"})
        assert response["Location"] == _my_matches(tournament)
        assert Referee.objects.filter(tournament=tournament, person__user=joiner).exists()
        assert held_keys(tournament, joiner) == {"soccer.scorekeeper"}
        req = Person.objects.get(user=joiner)
        assert req.status == Person.Status.APPROVED and req.join_link == link

    def test_form_reflects_effective_auto_approval(self, client, joiner, tournament):
        assert JoinLink.create_for(tournament).auto_approve is False
        roleless_link = JoinLink.create_for(tournament, auto_approve=True)
        roleless_html = client.get(_join_url(roleless_link.code)).content.decode()
        assert "Send request" in roleless_html  # no preset roles means approval is still required
        assert "Join as referee" not in roleless_html
        link = JoinLink.create_for(
            tournament, auto_approve=True, roles=roles(tournament, "soccer.scorekeeper")
        )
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

    def test_a_request_ranks_wanted_leagues_first_and_approval_wants_them_all(
        self, client, client_for, joiner, tournament, request_code
    ):
        """A waiting application keeps only ranked wishes, so approval wants every league."""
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
        assert rows == {"AA": True, "BB": True}

    def test_ticking_only_want_is_accepted(self, client, joiner, tournament, code):
        b = LeagueFactory(tournament=tournament, abbrev="BB")
        client.post(
            _join_url(code), {"first_name": "G", "last_name": "H", "wanted_leagues": [b.pk]}
        )
        rows = {
            e.league.abbrev: e.wants
            for e in Referee.objects.get(person__user=joiner).league_eligibilities.all()
        }
        assert rows == {"BB": True}

    def test_ticking_neither_list_is_refused(self, client, joiner, tournament, code):
        LeagueFactory(tournament=tournament, abbrev="AA")
        response = client.post(_join_url(code), {"first_name": "G", "last_name": "H"})
        assert response.status_code == 200
        assert not Referee.objects.filter(person__user=joiner).exists()

    def test_the_form_has_two_separate_choices_per_league(self, client, joiner, tournament, code):
        LeagueFactory(tournament=tournament, abbrev="AA")
        html = client.get(_join_url(code)).content.decode()
        assert 'name="leagues"' in html and 'name="wanted_leagues"' in html
        # W-25: the page ticks "Can" itself when "Want" is ticked.
        assert "js/join_leagues.js" in html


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
        assert ("join-links/" in html) is shown

    def test_shows_link_qr_and_code_when_on(self, client_for, tournament, code):
        html = self._html(client_for("host"), tournament)
        assert f'value="http://testserver/join/{code}/"' in html
        assert QR_MARKER in html
        assert 'data-copy-target="join-url-' in html
        assert 'value="deactivate"' in html and 'value="disable"' in html and "rotate" not in html
        assert "js/join_link.js" in html

    def test_offers_to_turn_it_on_when_off(self, client_for, tournament):
        html = self._html(client_for("host"), tournament)
        assert "New join link" in html
        assert QR_MARKER not in html

    @pytest.mark.parametrize(
        ("members", "joining", "note"),
        [
            (True, True, "also see the links that are on, on its main page, even referees you"),
            (True, False, "also see the links that are on, on its main page, even referees you"),
            (False, True, "Only organizers see the links, on this page."),
            (False, False, "Only organizers see the links, on this page."),
        ],
    )
    def test_says_who_else_sees_the_link(self, client_for, tournament, members, joining, note):
        tournament.show_join_link_to_members = members
        tournament.save(update_fields=["show_join_link_to_members"])
        if joining:
            JoinLink.create_for(tournament)
        html = " ".join(self._html(client_for("host"), tournament).split())
        assert note in html
        edit_url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
        assert f'<a href="{edit_url}">Change who sees them</a>' in html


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
        assert ("Invite people" in html) is shown
        assert (code in html) is shown

    @pytest.mark.parametrize("state", ["setting_off", "joining_off", "archived"])
    def test_hidden(self, client_for, tournament, code, state):
        if state == "setting_off":
            tournament.show_join_link_to_members = False
        elif state == "joining_off":
            _switch_off(tournament)
        else:
            tournament.is_archived = True
        tournament.save()
        html = self._html(client_for("referee"), tournament)
        assert "Invite people" not in html
        assert QR_MARKER not in html


def _query_count(client, url) -> int:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as queries:
        assert client.get(url).status_code == 200
    return len(queries)


def test_the_applications_and_join_links_pages_cost_the_same_however_many_rows(
    host_client, tournament
):
    """Each tick list names the roles as they are called here: looked up once, not per row."""
    pages = [
        reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})
        for name in ("applications", "join_links")
    ]

    def add_rows():
        link = JoinLink.create_for(
            tournament,
            label=f"Link {JoinLink.objects.count()}",
            roles=roles(tournament, "rescue.judge"),
        )
        make_applicant(tournament=tournament, join_link=link)
        make_applicant(tournament=tournament)

    add_rows()
    for url in pages:  # the first visit makes the default join links
        _query_count(host_client, url)
    few = [_query_count(host_client, url) for url in pages]
    add_rows()
    add_rows()
    assert [_query_count(host_client, url) for url in pages] == few


def test_an_auto_approve_link_never_grants_a_committee_role(client, joiner, tournament):
    link = JoinLink.create_for(
        tournament,
        auto_approve=True,
        roles=roles(tournament, "soccer.scorekeeper", "soccer.committee"),
    )
    client.post(_join_url(link.code), {"first_name": "Grace", "last_name": "Hopper"})
    assert held_keys(tournament, joiner) == {"soccer.scorekeeper"}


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
        "Soccer committee",
        "Soccer: Robot inspector",
    ]
