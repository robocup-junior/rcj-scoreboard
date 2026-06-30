"""Per-tournament 'my matches' view auto-resolved from the logged-in user."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory, UserFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _url(t):
    return reverse("tournament:my_matches", kwargs={"slug": t.slug})


def _match_in(tournament, scheduled_start):
    """Build a scheduled Match inside the given tournament."""
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    return MatchFactory(stage=stage, scheduled_start=scheduled_start)


def test_resolves_to_logged_in_users_referee(client):
    t = TournamentFactory(is_public=True)
    user = UserFactory()
    ref = RefereeFactory(tournament=t, user=user)
    MatchRefereeFactory(
        referee=ref,
        match=_match_in(t, datetime.datetime(2027, 3, 1, 12, tzinfo=TZ)),
    )
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 200
    assert b"My matches" in resp.content
    assert ref.last_name.encode() in resp.content


def test_anonymous_redirected_to_login(client):
    t = TournamentFactory(is_public=True)
    resp = client.get(_url(t))
    assert resp.status_code in (302, 301)
    assert "/accounts/login" in resp.headers["Location"]


def test_logged_in_non_referee_gets_404(client):
    t = TournamentFactory(is_public=True)
    user = UserFactory()
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 404


def test_referee_with_no_matches_sees_empty_state(client):
    t = TournamentFactory(is_public=True)
    user = UserFactory()
    RefereeFactory(tournament=t, user=user)
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 200
    assert b"No upcoming matches" in resp.content


def test_private_tournament_anon_gets_404_not_redirect(client):
    """Anon on a PRIVATE tournament must 404, not 302 (slug-existence leak guard).

    An anonymous user must get the same 404 response for a private
    tournament's my-matches URL as for a completely nonexistent slug, so
    that slug existence cannot be inferred from the HTTP status code.
    """
    private_t = TournamentFactory(is_public=False)
    # Anonymous request to a private tournament → 404, not login redirect
    resp_private = client.get(_url(private_t))
    assert resp_private.status_code == 404

    # Anonymous request to a nonexistent slug → also 404
    nonexistent_url = reverse("tournament:my_matches", kwargs={"slug": "does-not-exist"})
    resp_nonexistent = client.get(nonexistent_url)
    assert resp_nonexistent.status_code == 404


def test_linked_referee_reaches_schedule_on_private_tournament(client):
    """Linked referee on a PRIVATE tournament can open their own schedule.

    Regression for the #93 follow-up: tournaments default private and a
    referee link creates no membership, so LoginRequiredVisibleMixin used to
    404 in dispatch before the view body — making the home/sidebar "my
    matches" link dead for the common (private) case.
    """
    t = TournamentFactory(is_public=False)
    user = UserFactory()
    ref = RefereeFactory(tournament=t, user=user)
    MatchRefereeFactory(
        referee=ref,
        match=_match_in(t, datetime.datetime(2027, 3, 1, 12, tzinfo=TZ)),
    )
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 200
    assert ref.last_name.encode() in resp.content


def test_sidebar_link_present_only_for_referees(client):
    t = TournamentFactory(is_public=True)
    dash = reverse("tournament:dashboard", kwargs={"slug": t.slug})

    # Anonymous user
    assert b"My matches" not in client.get(dash).content

    non_ref = UserFactory()
    client.force_login(non_ref)
    assert b"My matches" not in client.get(dash).content

    ref_user = UserFactory()
    RefereeFactory(tournament=t, user=ref_user)
    client.force_login(ref_user)
    assert b"My matches" in client.get(dash).content
