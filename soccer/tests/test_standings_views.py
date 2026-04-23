"""Tests for host league standings view (#47)."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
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
