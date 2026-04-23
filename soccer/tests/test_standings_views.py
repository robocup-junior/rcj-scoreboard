"""Tests for host league standings view (#47)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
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


def _played(stage, home, away, hg, ag):
    """Completed match between specified teams. Auto-fills compute
    home_points/away_points from the tournament's points scheme."""
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.COMPLETED,
        home_goals=hg,
        away_goals=ag,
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


@pytest.mark.django_db
class TestStageStandingsRender:
    def test_rr_stage_renders_ranked_rows(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg, name="Alpha")
        t2 = TeamFactory(league=lg, name="Bravo")
        t3 = TeamFactory(league=lg, name="Charlie")
        for team in (t1, t2, t3):
            StageEntryFactory(stage=stage, team=team)
        _played(stage, t1, t2, 2, 0)
        _played(stage, t1, t3, 2, 0)
        _played(stage, t2, t3, 1, 1)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 200
        body = resp.content.decode()
        # All three teams rendered, Alpha first.
        alpha_pos = body.find("Alpha")
        bravo_pos = body.find("Bravo")
        charlie_pos = body.find("Charlie")
        assert 0 < alpha_pos < bravo_pos
        assert 0 < alpha_pos < charlie_pos

    def test_empty_stage_renders_empty_table(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 200
        assert b"No standings to show" in resp.content

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=True)
        lg_a = LeagueFactory(tournament=t)
        lg_b = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg_b)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg_a.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert resp.status_code == 404
