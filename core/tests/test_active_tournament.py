"""Where sign-in and ``/`` land (#220): a host's tournament, the user's one own tournament,
else the active one; and the banners naming the other active tournaments to staff."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from core.models import Tournament
from core.tests.auth_views_helpers import LOGIN_URL, _challenge, _verify
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.tests.landing_helpers import _my_reviews, _reviewer
from core.web.landing import post_login_url
from tests.audit_guard import unlogged_writes
from tests.helpers import get_home, give_permission

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


def _live(**kwargs):
    today = datetime.date.today()
    kwargs.setdefault("is_public", True)
    return TournamentFactory(
        start_date=today - datetime.timedelta(days=1),
        end_date=today + datetime.timedelta(days=1),
        timezone="UTC",
        **kwargs,
    )


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def _member(tournament, user=None):
    """A host of ``tournament``."""
    return TournamentMembershipFactory(tournament=tournament, user=user or UserFactory()).user


def _committee(tournament, user=None):
    """Linked to ``tournament`` without hosting it: a committee member."""
    user = user or UserFactory()
    give_permission(user, tournament, "soccer.committee")
    return user


def _reset():
    """No tournament is running, hosted or used any more: they are all archived."""
    with unlogged_writes("test data: archive what an earlier step made"):
        Tournament.objects.update(is_archived=True, archived_at=timezone.now())


def _past():
    day = datetime.date(2024, 5, 1)
    return TournamentFactory(start_date=day, end_date=day)


@pytest.mark.sweep
def test_post_login_lands_in_the_tournament_by_dates_membership_and_archive():
    tournament = _live()
    user = UserFactory()
    assert post_login_url(user) == _dashboard(tournament)
    tournament.start_date = tournament.end_date = datetime.date(2020, 1, 1)
    tournament.save()
    assert post_login_url(user) == settings.LOGIN_REDIRECT_URL, "the dates only"
    _reset()

    _live(is_archived=True)
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL, "archived is not used"
    _reset()

    first, second = _live(), _live()
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL
    assert post_login_url(_committee(second)) == _dashboard(second), "the members' one"
    both = _committee(first)
    _committee(second, both)
    assert post_login_url(both) == settings.LOGIN_REDIRECT_URL, "two active: stay home"
    _reset()

    # One own tournament is the landing, active or not.
    own = TournamentFactory()  # starts in 30 days
    host = _member(own)
    assert post_login_url(host) == _dashboard(own)
    _live()  # an unrelated one running now doesn't change it
    assert post_login_url(host) == _dashboard(own)
    _reset()

    user = _committee(TournamentFactory())
    _committee(TournamentFactory(), user)
    assert post_login_url(user) == settings.LOGIN_REDIRECT_URL, "two own: not own"
    running = _live()
    assert post_login_url(user) == _dashboard(running), "two own fall back to the active one"
    _reset()

    running = _live(is_public=False)
    user = _member(running)
    _member(TournamentFactory(is_archived=True), user)
    assert post_login_url(user) == _dashboard(running)
    running.is_archived = True
    running.save()
    assert post_login_url(user) == settings.LOGIN_REDIRECT_URL, "an archived own one"
    _reset()

    admin = UserFactory(is_superuser=True)
    TournamentFactory(is_public=False)
    assert post_login_url(admin) == settings.LOGIN_REDIRECT_URL, "admin rights are not own"
    running = _live()
    assert post_login_url(admin) == _dashboard(running)
    own = TournamentFactory()
    _member(own, admin)
    assert post_login_url(admin) == _dashboard(own)
    _reset()


@pytest.mark.sweep
def test_post_login_lands_by_hosts_reviewers_past_tournaments_and_the_tournaments_day():
    """Sweep: the rarer landing cases; the default run keeps the dates, membership and archive
    rules of the test above."""
    # A host of two lands in the active one; a host who also reviews lands in the tournament.
    host = _member(TournamentFactory())  # upcoming
    running = _live(is_public=False)
    _member(running, host)
    assert post_login_url(host) == _dashboard(running)
    reviewer, _, _ = _reviewer()
    hosted = TournamentFactory()
    _member(hosted, reviewer)
    assert post_login_url(reviewer) == _dashboard(hosted)
    _reset()

    host = _member(_past())
    later = TournamentFactory(
        start_date=datetime.date.today() + datetime.timedelta(days=90),
        end_date=datetime.date.today() + datetime.timedelta(days=91),
    )
    soon = TournamentFactory()  # starts in 30 days
    _member(later, host)
    _member(soon, host)
    _live()  # an unrelated active one doesn't count for a host
    assert post_login_url(host) == _dashboard(soon), "none active: the upcoming one"
    last = _member(_past())
    newer = TournamentFactory(
        start_date=datetime.date(2025, 6, 1), end_date=datetime.date(2025, 6, 2)
    )
    _member(newer, last)
    assert post_login_url(last) == _dashboard(newer), "else the last past one"
    _reset()

    host = _member(_live(is_archived=True))
    assert post_login_url(host) == settings.LOGIN_REDIRECT_URL
    upcoming = TournamentFactory()
    _member(upcoming, host)
    assert post_login_url(host) == _dashboard(upcoming), "an archived hosted one is ignored"
    _reset()

    # UTC+14 and UTC-11 are 25 h apart, so their dates always differ.
    ahead = datetime.datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    tournament = TournamentFactory(
        is_public=True, start_date=ahead, end_date=ahead, timezone="Pacific/Kiritimati"
    )
    assert post_login_url(UserFactory()) == _dashboard(tournament)
    tournament.timezone = "Pacific/Pago_Pago"
    tournament.save()
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL, "the tournament's day"


def _sign_in(client, user, **post):
    cache.clear()  # the login rate limit
    client.post(LOGIN_URL, {"email": user.email, **post})
    return _verify(client, user, _challenge(client))["Location"]


def test_sign_in_and_root_land_in_the_tournament_and_home_stays_reachable(client):
    tournament = _live(is_public=False)
    user = UserFactory()
    # A private tournament is only used for its members.
    assert get_home(client).status_code == 200
    member = _member(tournament)
    client.force_login(member)
    assert client.get(HOME)["Location"] == _dashboard(tournament)
    client.logout()
    tournament.is_public = True
    tournament.save()

    assert _sign_in(client, user) == _dashboard(tournament)
    assert get_home(client).status_code == 200
    client.logout()
    # The next page wins over the tournament.
    assert _sign_in(client, UserFactory(), next="/accounts/settings/") == "/accounts/settings/"
    client.logout()
    for next_url in ("/", "/?view=all", "http://testserver/"):
        assert _sign_in(client, UserFactory(), next=next_url) == next_url
        # The browser follows the redirect with the sign-in page as referer (a page of this site).
        referer = {"referer": "http://testserver/accounts/login/"}
        assert client.get(next_url, headers=referer).status_code == 200, next_url
        client.logout()
    # A reviewer lands in my reviews.
    reviewer, _, _ = _reviewer(tournament)
    assert _sign_in(client, reviewer) == _my_reviews(tournament)
    assert get_home(client).status_code == 200
    client.logout()

    # Root lands in the tournament every time, signed in or not.
    for signed_in in (False, True):
        if signed_in:
            client.force_login(user)
        response = client.get(HOME)
        assert response.status_code == 302
        assert response["Location"] == _dashboard(tournament)
        assert get_home(client).status_code == 200
    client.logout()
    # A phone that never closes its browser: the bookmark at 13:00 lands like the one at 09:00.
    for _ in range(3):
        assert client.get(HOME)["Location"] == _dashboard(tournament)
        outside = {"referer": "https://example.com/"}
        assert client.get(HOME, headers=outside)["Location"] == _dashboard(tournament)
    assert "landed" not in client.cookies
    # The logo and a home link from inside the site do not redirect.
    inside = {"referer": f"http://testserver{_dashboard(tournament)}"}
    for _ in range(2):
        assert client.get(HOME, headers=inside).status_code == 200
    # The next active tournament is where root lands next.
    tournament.is_archived = True
    tournament.save()
    second = _live()
    assert client.get(HOME)["Location"] == _dashboard(second)
    assert get_home(client).status_code == 200


@pytest.mark.sweep
def test_the_one_own_tournament_is_where_sign_in_and_root_land_unless_next_says_otherwise(client):
    own = TournamentFactory()  # starts in 30 days
    host = _member(own)
    _live()  # an unrelated one running now doesn't change it
    assert _sign_in(client, host) == _dashboard(own)
    assert get_home(client).status_code == 200
    assert client.get(HOME)["Location"] == _dashboard(own)
    client.logout()
    other = _member(own)  # signing in again needs another account
    assert _sign_in(client, other, next="/accounts/settings/") == "/accounts/settings/"


def _cut(html):
    start = html.find('id="running-banner"')
    return "" if start < 0 else html[start : html.index("</div>", start)]


def _banner(client, tournament):
    return _cut(client.get(_dashboard(tournament)).content.decode())


def _tag_banner(user, tournament):
    """The banner for a caller who can change something here, without loading the page: the
    page only adds who that is (``nav_caps``), which ``_banner`` checks through the page."""
    from django.template.loader import render_to_string
    from django.test import RequestFactory

    from core.templatetags.nav_extras import running_banner

    request = RequestFactory().get("/")
    request.user = user
    ctx = running_banner({"nav_caps": True, "request": request}, tournament)
    return _cut(render_to_string("tournament/_running_banner.html", ctx)) if ctx else ""


@pytest.fixture
def admin_client(client):
    """Someone who can change every tournament, so sees every banner."""
    client.force_login(UserFactory(is_superuser=True))
    return client


@pytest.mark.sweep
def test_the_banner_names_the_other_active_tournaments_to_those_who_can_change_this_one(client):
    """Page loads are the dashboard's (1 s each): the who-sees part uses them, the rest the tag."""
    here = TournamentFactory(is_public=True)
    admin = UserFactory(is_superuser=True)
    assert _tag_banner(admin, here) == "", "nothing else is active"
    assert _tag_banner(admin, _live()) == "", "the active one itself"
    assert _tag_banner(admin, TournamentFactory(is_public=True, is_archived=True)) == ""
    _reset()

    running = _live(name="RoboCup 2027")
    here = TournamentFactory(is_public=True, name="RoboCup 2026")
    banner = _tag_banner(admin, here)
    assert "alert-warning" in banner
    assert f'href="{_dashboard(running)}">RoboCup 2027</a> is running now.' in banner
    assert "You're in RoboCup 2026." in banner

    # Only people who can change the tournament see it (through the page).
    assert _banner(client, here) == ""
    visitor = UserFactory()
    client.force_login(visitor)
    team = TeamFactory(league=LeagueFactory(tournament=here))
    team.contacts.create(email=visitor.email, kind="member")
    assert _banner(client, here) == ""
    committee = UserFactory()
    give_permission(committee, here, "soccer.committee")
    client.force_login(committee)
    assert "RoboCup 2027" in _banner(client, here)
    host = _member(here)
    client.force_login(host)
    assert "RoboCup 2027" in _banner(client, here)

    # A private active tournament is named only to its members.
    secret = _live(is_public=False, name="Secret Cup")
    assert "Secret Cup" not in _tag_banner(host, here)
    assert "Secret Cup" not in _tag_banner(admin, here)
    assert "Secret Cup" in _tag_banner(_member(here, _member(secret)), here)
    _reset()

    first, second = _live(name="Open A"), _live(name="Open B")
    for here, other in ((first, second), (second, first)):  # two active name each other
        banner = _tag_banner(admin, here)
        assert "Several tournaments are running now." in banner
        assert f"You're in {here.name}; also running:" in banner
        assert f'href="{_dashboard(other)}">{other.name}</a>' in banner
    client.force_login(admin)
    banner = _banner(client, TournamentFactory(is_public=True, name="Old"))
    assert "are running now.</strong>" in banner
    assert f'href="{_dashboard(first)}">Open A</a>, ' in banner
    assert f'href="{_dashboard(second)}">Open B</a>' in banner
