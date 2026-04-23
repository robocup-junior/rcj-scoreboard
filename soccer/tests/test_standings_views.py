"""Tests for host league standings view (#47)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _completed(stage, home_goals, away_goals):
    """Seed a COMPLETED match with the reported_by/reported_at fields
    Match.clean() requires."""
    return MatchFactory(
        stage=stage,
        status=Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )


@pytest.mark.django_db
class TestStandingsUrls:
    """Both URLs reverse and route to a reachable view."""

    def test_league_leaf_url_resolves(self):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        url = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        assert url == f"/t/{t.slug}/leagues/{lg.abbrev}/standings/"

    def test_stage_url_resolves(self):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        assert url == f"/t/{t.slug}/leagues/{lg.abbrev}/stages/{stage.pk}/standings/"


@pytest.mark.django_db
class TestStandingsPermissions:
    """Visibility gate: private tournaments 404 for non-members."""

    def test_public_tournament_anon_gets_200(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 200

    def test_private_tournament_anon_gets_404(self, client):
        t = TournamentFactory(is_public=False)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 404

    def test_nonexistent_tournament_gets_404(self, client):
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": "does-not-exist", "abbrev": "XXX", "pk": 1},
        )
        resp = client.get(url)
        assert resp.status_code == 404


@pytest.mark.django_db
class TestLeafRedirect:
    def test_redirects_to_current_stage(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0)
        s1 = StageFactory(league=lg, order=1)
        # s0 is complete; s1 has a scheduled match (live)
        _completed(s0, 1, 0)
        MatchFactory(stage=s1)  # default status SCHEDULED, default teams
        leaf = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        resp = client.get(leaf)
        assert resp.status_code == 302
        stage_url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s1.pk},
        )
        assert resp.url == stage_url

    def test_empty_state_when_no_reviewable_stage(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        StageFactory(league=lg, order=0)
        # No matches at all → current_stage_for_league returns None
        leaf = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        resp = client.get(leaf)
        assert resp.status_code == 200
        assert b"No active stage" in resp.content
