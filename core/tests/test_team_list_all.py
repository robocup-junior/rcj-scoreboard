"""Tests for the tournament-wide teams list (/t/<slug>/teams/).

The existing per-league ``team_list`` view requires a league abbrev
in the URL. This view aggregates teams across every league in the
tournament so the sidebar's Teams row has a real destination.
"""

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _url(tournament):
    return reverse(
        "tournament:team_list_all",
        kwargs={"slug": tournament.slug},
    )


class TestTournamentTeamListVisibility:
    """Mirrors PublicOrMemberMixin contract."""

    def test_public_anon_gets_200(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        TeamFactory(league=league, name="Public Team")
        resp = client.get(_url(t))
        assert resp.status_code == 200
        assert b"Public Team" in resp.content

    def test_private_anon_gets_404(self, client):
        t = TournamentFactory(is_public=False)
        resp = client.get(_url(t))
        assert resp.status_code == 404

    def test_private_member_gets_200(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        TeamFactory(league=league, name="Private Team")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client.force_login(user)
        resp = client.get(_url(t))
        assert resp.status_code == 200
        assert b"Private Team" in resp.content

    def test_private_non_member_gets_404(self, client):
        t = TournamentFactory(is_public=False)
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(_url(t))
        assert resp.status_code == 404


class TestTournamentTeamListContent:
    def test_teams_grouped_by_league_in_order(self, client):
        t = TournamentFactory(is_public=True)
        league_b = LeagueFactory(tournament=t, abbrev="LB", name="Second", order=2)
        league_a = LeagueFactory(tournament=t, abbrev="LA", name="First", order=1)
        TeamFactory(league=league_a, name="Alpha")
        TeamFactory(league=league_b, name="Beta")
        resp = client.get(_url(t))
        html = resp.content.decode()
        # Both leagues and both teams appear, league_a section before league_b.
        assert "First" in html
        assert "Second" in html
        assert html.index("First") < html.index("Second")
        assert html.index("Alpha") < html.index("Beta")

    def test_other_tournament_teams_excluded(self, client):
        # Two tournaments share a client session; the view must only
        # show teams whose league belongs to the scoped tournament.
        mine = TournamentFactory(is_public=True)
        others = TournamentFactory(is_public=True)
        my_league = LeagueFactory(tournament=mine)
        other_league = LeagueFactory(tournament=others)
        TeamFactory(league=my_league, name="Mine-team")
        TeamFactory(league=other_league, name="Other-team")
        resp = client.get(_url(mine))
        html = resp.content.decode()
        assert "Mine-team" in html
        assert "Other-team" not in html

    def test_empty_tournament_renders_empty_state(self, client):
        t = TournamentFactory(is_public=True)
        resp = client.get(_url(t))
        assert resp.status_code == 200
        assert b"No teams yet" in resp.content

    def test_sidebar_links_here(self, client):
        """The sidebar's Teams row links to this URL."""
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client.force_login(user)
        # Any tournament-scoped page renders the sidebar.
        dashboard = client.get(f"/t/{t.slug}/")
        assert dashboard.status_code == 200
        assert _url(t).encode() in dashboard.content
