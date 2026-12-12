"""Where sign-in and ``/`` land (#220): a host's tournament, the user's one own tournament,
else the active one; and the banners naming the other active tournaments to staff."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse

from core.tests.auth_views_helpers import LOGIN_URL, _challenge, _verify
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.web.landing import post_login_url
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


def test_sign_in_lands_in_the_tournament_during_its_dates_only():
    tournament = _live()
    user = UserFactory()
    assert post_login_url(user) == _dashboard(tournament)
    tournament.start_date = tournament.end_date = datetime.date(2020, 1, 1)
    tournament.save()
    assert post_login_url(user) == settings.LOGIN_REDIRECT_URL


def test_next_wins_over_the_active_tournament(client):
    cache.clear()  # the login rate limit
    _live()
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email, "next": "/accounts/settings/"})
    assert _verify(client, user, _challenge(client))["Location"] == "/accounts/settings/"


def test_sign_in_lands_in_the_tournament_and_home_stays_reachable(client):
    cache.clear()  # the login rate limit
    tournament = _live()
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email})
    assert _verify(client, user, _challenge(client))["Location"] == _dashboard(tournament)
    assert get_home(client).status_code == 200


def test_reviewer_sign_in_lands_in_my_reviews_and_home_stays_reachable(client):
    from core.tests.landing_helpers import _my_reviews, _reviewer

    cache.clear()
    tournament = _live()
    user, _, _ = _reviewer(tournament)
    client.post(LOGIN_URL, {"email": user.email})
    assert _verify(client, user, _challenge(client))["Location"] == _my_reviews(tournament)
    assert get_home(client).status_code == 200


@pytest.mark.parametrize("next_url", ["/", "/?view=all", "http://testserver/"])
def test_next_home_is_not_overridden_by_the_active_tournament(client, next_url):
    cache.clear()
    _live()
    user = UserFactory()
    client.post(LOGIN_URL, {"email": user.email, "next": next_url})
    assert _verify(client, user, _challenge(client))["Location"] == next_url
    # The browser follows the redirect with the sign-in page as referer (a page of this site).
    assert (
        client.get(next_url, headers={"referer": "http://testserver/accounts/login/"}).status_code
        == 200
    )


def test_a_private_tournament_is_only_used_for_its_members(client):
    tournament = _live(is_public=False)
    assert get_home(client).status_code == 200
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL
    assert post_login_url(UserFactory(is_superuser=True)) == settings.LOGIN_REDIRECT_URL
    member = _member(tournament)
    assert post_login_url(member) == _dashboard(tournament)
    client.force_login(member)
    assert client.get(HOME)["Location"] == _dashboard(tournament)


def test_two_active_tournaments_pick_the_members_one_or_stay_home():
    first, second = _live(), _live()
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL
    assert post_login_url(_committee(second)) == _dashboard(second)
    both = _committee(first)
    _committee(second, both)
    assert post_login_url(both) == settings.LOGIN_REDIRECT_URL


def test_an_archived_tournament_is_not_used():
    _live(is_archived=True)
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL


def test_one_own_tournament_is_the_landing_even_when_not_active(client):
    cache.clear()  # the login rate limit
    own = TournamentFactory()  # starts in 30 days
    host = _member(own)
    assert post_login_url(host) == _dashboard(own)
    _live()  # an unrelated one running now doesn't change it
    client.post(LOGIN_URL, {"email": host.email})
    assert _verify(client, host, _challenge(client))["Location"] == _dashboard(own)
    assert get_home(client).status_code == 200


def test_next_wins_over_the_own_tournament(client):
    cache.clear()  # the login rate limit
    host = _member(TournamentFactory())
    client.post(LOGIN_URL, {"email": host.email, "next": "/accounts/settings/"})
    assert _verify(client, host, _challenge(client))["Location"] == "/accounts/settings/"


def test_one_own_tournament_is_where_root_lands(client):
    own = TournamentFactory()
    client.force_login(_member(own))
    assert client.get(HOME)["Location"] == _dashboard(own)
    assert get_home(client).status_code == 200


def test_two_own_tournaments_fall_back_to_the_active_one():
    user = _committee(TournamentFactory())
    _committee(TournamentFactory(), user)
    assert post_login_url(user) == settings.LOGIN_REDIRECT_URL
    running = _live()
    assert post_login_url(user) == _dashboard(running)


def test_an_archived_own_tournament_does_not_count():
    running = _live(is_public=False)
    user = _member(running)
    _member(TournamentFactory(is_archived=True), user)
    assert post_login_url(user) == _dashboard(running)
    running.is_archived = True
    running.save()
    assert post_login_url(user) == settings.LOGIN_REDIRECT_URL


def test_admin_rights_are_no_own_tournament():
    admin = UserFactory(is_superuser=True)
    TournamentFactory(is_public=False)
    assert post_login_url(admin) == settings.LOGIN_REDIRECT_URL
    running = _live()
    assert post_login_url(admin) == _dashboard(running)
    own = TournamentFactory()
    _member(own, admin)
    assert post_login_url(admin) == _dashboard(own)


def _past():
    day = datetime.date(2024, 5, 1)
    return TournamentFactory(start_date=day, end_date=day)


def test_a_host_of_two_lands_in_the_active_one(client):
    host = _member(TournamentFactory())  # upcoming
    running = _live(is_public=False)
    _member(running, host)
    assert post_login_url(host) == _dashboard(running)
    client.force_login(host)
    assert client.get(HOME)["Location"] == _dashboard(running)
    assert get_home(client).status_code == 200


def test_a_host_with_none_active_lands_in_the_upcoming_one_else_the_last_past_one():
    host = _member(_past())
    later = TournamentFactory(
        start_date=datetime.date.today() + datetime.timedelta(days=90),
        end_date=datetime.date.today() + datetime.timedelta(days=91),
    )
    soon = TournamentFactory()  # starts in 30 days
    _member(later, host)
    _member(soon, host)
    _live()  # an unrelated active one doesn't count for a host
    assert post_login_url(host) == _dashboard(soon)
    last = _member(_past())
    newer = TournamentFactory(
        start_date=datetime.date(2025, 6, 1), end_date=datetime.date(2025, 6, 2)
    )
    _member(newer, last)
    assert post_login_url(last) == _dashboard(newer)


def test_a_host_who_also_reviews_lands_in_the_tournament_not_my_reviews():
    from core.tests.landing_helpers import _reviewer

    user, _, _ = _reviewer()
    hosted = TournamentFactory()
    _member(hosted, user)
    assert post_login_url(user) == _dashboard(hosted)


def test_an_archived_hosted_tournament_is_ignored():
    host = _member(_live(is_archived=True))
    assert post_login_url(host) == settings.LOGIN_REDIRECT_URL
    upcoming = TournamentFactory()
    _member(upcoming, host)
    assert post_login_url(host) == _dashboard(upcoming)


def test_the_day_boundary_is_the_tournaments_own():
    # UTC+14 and UTC-11 are 25 h apart, so their dates always differ.
    ahead = datetime.datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    tournament = TournamentFactory(
        is_public=True, start_date=ahead, end_date=ahead, timezone="Pacific/Kiritimati"
    )
    assert post_login_url(UserFactory()) == _dashboard(tournament)
    tournament.timezone = "Pacific/Pago_Pago"
    tournament.save()
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL


@pytest.mark.parametrize("signed_in", [False, True])
def test_root_lands_in_the_tournament_every_time_and_home_stays_reachable(client, signed_in):
    tournament = _live()
    if signed_in:
        client.force_login(UserFactory())
    response = client.get(HOME)
    assert response.status_code == 302
    assert response["Location"] == _dashboard(tournament)
    assert get_home(client).status_code == 200


def test_a_second_visit_from_outside_in_the_same_session_lands_again(client):
    # A phone that never closes its browser: the bookmark at 13:00 lands like the one at 09:00.
    tournament = _live()
    for _ in range(3):
        assert client.get(HOME)["Location"] == _dashboard(tournament)
        assert client.get(HOME, headers={"referer": "https://example.com/"})["Location"] == (
            _dashboard(tournament)
        )
    assert "landed" not in client.cookies


def test_the_logo_and_home_link_from_inside_the_site_do_not_redirect(client):
    tournament = _live()
    assert client.get(HOME)["Location"] == _dashboard(tournament)
    inside = f"http://testserver{_dashboard(tournament)}"
    for _ in range(2):
        assert client.get(HOME, headers={"referer": inside}).status_code == 200


def test_the_next_active_tournament_is_where_root_lands_next(client):
    first = _live()
    assert client.get(HOME)["Location"] == _dashboard(first)
    first.is_archived = True
    first.save()
    second = _live()
    assert client.get(HOME)["Location"] == _dashboard(second)
    assert get_home(client).status_code == 200


def test_a_home_link_inside_the_site_never_redirects(client):
    tournament = _live()
    inside = f"http://testserver{_dashboard(tournament)}"
    assert client.get(HOME, headers={"referer": inside}).status_code == 200
    outside = client.get(HOME, headers={"referer": "https://example.com/"})
    assert outside["Location"] == _dashboard(tournament)


def _banner(client, tournament):
    html = client.get(_dashboard(tournament)).content.decode()
    start = html.find('id="running-banner"')
    return "" if start < 0 else html[start : html.index("</div>", start)]


@pytest.fixture
def admin_client(client):
    """Someone who can change every tournament, so sees every banner."""
    client.force_login(UserFactory(is_superuser=True))
    return client


def test_another_tournament_warns_that_the_active_one_is_running(admin_client):
    running = _live(name="RoboCup 2027")
    here = TournamentFactory(is_public=True, name="RoboCup 2026")
    banner = _banner(admin_client, here)
    assert "alert-warning" in banner
    assert f'href="{_dashboard(running)}">RoboCup 2027</a> is running now.' in banner
    assert "You're in RoboCup 2026." in banner


def test_the_banner_is_only_for_people_who_can_change_the_tournament(client):
    _live(name="RoboCup 2027")
    here = TournamentFactory(is_public=True)
    assert _banner(client, here) == ""
    visitor = UserFactory()
    client.force_login(visitor)
    assert _banner(client, here) == ""
    team = TeamFactory(league=LeagueFactory(tournament=here))
    team.contacts.create(email=visitor.email, kind="member")
    assert _banner(client, here) == ""
    committee = UserFactory()
    give_permission(committee, here, "soccer.committee")
    client.force_login(committee)
    assert "RoboCup 2027" in _banner(client, here)
    client.force_login(_member(here))
    assert "RoboCup 2027" in _banner(client, here)


def test_no_banner_when_nothing_else_is_active(admin_client):
    here = TournamentFactory(is_public=True)
    assert _banner(admin_client, here) == ""
    assert _banner(admin_client, _live()) == ""
    archived = TournamentFactory(is_public=True, is_archived=True)
    assert _banner(admin_client, archived) == ""


def test_two_active_tournaments_name_each_other(admin_client):
    first, second = _live(name="Open A"), _live(name="Open B")
    for here, other in ((first, second), (second, first)):
        banner = _banner(admin_client, here)
        assert "Several tournaments are running now." in banner
        assert f"You're in {here.name}; also running:" in banner
        assert f'href="{_dashboard(other)}">{other.name}</a>' in banner


def test_a_private_active_tournament_is_named_only_to_its_members(client):
    secret = _live(is_public=False, name="Secret Cup")
    here = TournamentFactory(is_public=True)
    client.force_login(_member(here))
    assert _banner(client, here) == ""
    client.force_login(UserFactory(is_superuser=True))
    assert _banner(client, here) == ""
    client.force_login(_member(here, _member(secret)))
    assert "Secret Cup" in _banner(client, here)


def test_several_active_ones_are_all_named_in_another_tournament(admin_client):
    first, second = _live(name="Open A"), _live(name="Open B")
    banner = _banner(admin_client, TournamentFactory(is_public=True, name="Old"))
    assert "are running now.</strong>" in banner
    assert f'href="{_dashboard(first)}">Open A</a>, ' in banner
    assert f'href="{_dashboard(second)}">Open B</a>' in banner
