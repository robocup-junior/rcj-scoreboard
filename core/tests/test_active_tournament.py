"""Where sign-in and ``/`` land (#220): a host's tournament, the user's one own tournament,
else the active one; and the banners naming the other active tournaments to staff."""

import datetime

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.tests.auth_views_helpers import LOGIN_URL, _challenge, _verify
from core.tests.factories import (
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.tests.landing_helpers import _my_reviews, _reviewer
from tests.helpers import get_home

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


@pytest.fixture
def admin_client(client):
    """Someone who can change every tournament, so sees every banner."""
    client.force_login(UserFactory(is_superuser=True))
    return client
