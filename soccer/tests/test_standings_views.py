"""Tests for host league standings view (#47)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Stage
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _completed(stage, home_goals, away_goals, *, home=None, away=None):
    """Seed a COMPLETED match with the reported_by/reported_at fields
    Match.clean() requires.

    Pass ``home=`` and ``away=`` to control team selection; leave
    them None to let MatchFactory pick fresh teams in the stage's
    league.
    """
    kwargs = dict(
        stage=stage,
        status=Match.Status.COMPLETED,
        home_goals=home_goals,
        away_goals=away_goals,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
    if home is not None:
        kwargs["home_team"] = home
    if away is not None:
        kwargs["away_team"] = away
    return MatchFactory(**kwargs)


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
        _completed(stage, 2, 0, home=t1, away=t2)
        _completed(stage, 2, 0, home=t1, away=t3)
        _completed(stage, 1, 1, home=t2, away=t3)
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


def _seed_source_link(target, source):
    """Wire ``target.soccer_config.seed_source_stage`` to ``source``."""
    target.soccer_config.seed_source_stage = source
    target.soccer_config.save(update_fields=["seed_source_stage"])


@pytest.mark.django_db
class TestCutLineAndFallbackBadges:
    def test_cut_line_renders_between_qualifiers_and_non(self, client):
        """With capacity=2 and 4 teams, the template should emit a
        data-cut="true" marker on the first non-qualifier row so CSS
        can draw the accent rule. Qualifying rows carry
        data-qualifies="true"; non-qualifying carry
        data-qualifies="false"."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        source = StageFactory(league=lg, order=0, stage_type="round_robin")
        target = StageFactory(league=lg, order=1, stage_type="single_elim")
        SoccerStageConfigFactory(stage=target, se_bracket_size=2)
        _seed_source_link(target, source)
        t1 = TeamFactory(league=lg, name="Alpha")
        t2 = TeamFactory(league=lg, name="Bravo")
        t3 = TeamFactory(league=lg, name="Charlie")
        t4 = TeamFactory(league=lg, name="Delta")
        for team in (t1, t2, t3, t4):
            StageEntryFactory(stage=source, team=team)
        # All-pairs, deterministic so Alpha > Bravo > Charlie > Delta
        _completed(source, 4, 0, home=t1, away=t2)
        _completed(source, 4, 0, home=t1, away=t3)
        _completed(source, 4, 0, home=t1, away=t4)
        _completed(source, 3, 0, home=t2, away=t3)
        _completed(source, 3, 0, home=t2, away=t4)
        _completed(source, 2, 0, home=t3, away=t4)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": source.pk},
        )
        resp = client.get(url)
        body = resp.content.decode()
        assert 'data-qualifies="true"' in body  # Alpha, Bravo
        assert 'data-qualifies="false"' in body  # Charlie, Delta
        # The cut marker is on the first non-qualifier row
        assert 'data-cut="true"' in body
        # Exactly one cut row across the four data rows.
        assert body.count('data-cut="true"') == 1

    def test_no_cut_marker_when_stage_not_eligible_source(self, client):
        """When cut is None (no SE-seeded next stage), rows should
        NOT carry data-qualifies or data-cut markers."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg)
        t2 = TeamFactory(league=lg)
        StageEntryFactory(stage=stage, team=t1)
        StageEntryFactory(stage=stage, team=t2)
        _completed(stage, 1, 0, home=t1, away=t2)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        assert "data-cut=" not in body
        assert "data-qualifies=" not in body

    def test_fallback_badge_rendered_for_marked_rows(self, client):
        """A row whose resolved_by_fallback=True should render the
        'tie broken by start number' badge. Craft a RR where two
        teams draw so standings.compute falls back to the
        deterministic ordering."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg, name="Alpha")
        t2 = TeamFactory(league=lg, name="Bravo")
        for team in (t1, t2):
            StageEntryFactory(stage=stage, team=team)
        _completed(stage, 1, 1, home=t1, away=t2)  # draw
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        # Both teams tied on points+GD; fallback will mark one with
        # resolved_by_fallback=True.
        assert "tie broken by start number" in body


@pytest.mark.django_db
class TestRoundRobinMultiGroup:
    def test_multi_group_stage_renders_per_group_and_overall(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        # Two groups, two teams each
        g1_teams = [TeamFactory(league=lg, name=f"G1_{i}") for i in range(2)]
        g2_teams = [TeamFactory(league=lg, name=f"G2_{i}") for i in range(2)]
        for team in g1_teams:
            StageEntryFactory(stage=stage, team=team, group=1)
        for team in g2_teams:
            StageEntryFactory(stage=stage, team=team, group=2)
        m1 = _completed(stage, 2, 0, home=g1_teams[0], away=g1_teams[1])
        m2 = _completed(stage, 1, 1, home=g2_teams[0], away=g2_teams[1])
        m1.group = 1
        m1.save()
        m2.group = 2
        m2.save()
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        body = resp.content.decode()
        # Per-group headers
        assert "Group 1" in body
        assert "Group 2" in body
        # Overall header
        assert "Overall" in body
        # All four teams appear somewhere in the rendered body
        for team in g1_teams + g2_teams:
            assert team.name in body


@pytest.mark.django_db
class TestStageSelector:
    def test_selector_lists_reachable_stages_only(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding")
        s1 = StageFactory(league=lg, order=1, name="Groups")
        # s2 is draft with no matches — should not appear in selector
        s2 = StageFactory(league=lg, order=2, name="Playoffs")
        _completed(s0, 1, 0)
        MatchFactory(stage=s1)  # scheduled, default teams
        # s2 intentionally has no matches
        del s2
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s0.pk},
        )
        body = client.get(url).content.decode()
        assert "Seeding" in body
        assert "Groups" in body
        assert "Playoffs" not in body

    def test_selector_marks_current_stage(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding")
        _completed(s0, 1, 0)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s0.pk},
        )
        body = client.get(url).content.decode()
        assert f'value="{s0.pk}"' in body
        assert "selected" in body

    def test_selector_includes_open_stage_without_matches(self, client):
        """An OPEN stage with no matches yet should still appear —
        host may want to navigate there even before first match."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding", status=Stage.Status.OPEN)
        _completed(s0, 1, 0)
        StageFactory(league=lg, order=1, name="Playoffs", status=Stage.Status.OPEN)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s0.pk},
        )
        body = client.get(url).content.decode()
        assert "Seeding" in body
        assert "Playoffs" in body  # open-with-no-matches stays visible

    def test_selector_always_includes_current_stage(self, client):
        """Landing on a per-stage URL for an empty-draft stage should
        NOT strand the host — the current stage is always in the
        selector even if the rule would hide it."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding", status=Stage.Status.OPEN)
        _completed(s0, 1, 0)
        # s1 is a draft with no matches — the rule hides it.
        s1 = StageFactory(league=lg, order=1, name="Playoffs", status=Stage.Status.DRAFT)
        # But landing on s1's URL should still include s1 in the selector.
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s1.pk},
        )
        body = client.get(url).content.decode()
        assert "Seeding" in body
        assert "Playoffs" in body  # current-stage override

    def test_selector_hides_draft_stage_without_matches(self, client):
        """Negative: draft + no matches → hidden, as before."""
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        s0 = StageFactory(league=lg, order=0, name="Seeding", status=Stage.Status.OPEN)
        _completed(s0, 1, 0)
        StageFactory(league=lg, order=1, name="Playoffs", status=Stage.Status.DRAFT)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": s0.pk},
        )
        body = client.get(url).content.decode()
        assert "Seeding" in body
        assert "Playoffs" not in body


@pytest.mark.django_db
class TestLastUpdatedHeader:
    def test_header_shows_timesince_for_latest_match(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        t1 = TeamFactory(league=lg)
        t2 = TeamFactory(league=lg)
        StageEntryFactory(stage=stage, team=t1)
        StageEntryFactory(stage=stage, team=t2)
        _completed(stage, 1, 0, home=t1, away=t2)
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        assert "Updated" in body
        assert "ago" in body

    def test_header_absent_when_no_matches(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg, stage_type="round_robin")
        url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        body = client.get(url).content.decode()
        assert "Updated" not in body


@pytest.mark.django_db
class TestLeagueDetailLink:
    def test_league_detail_shows_standings_button(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        StageFactory(league=lg)
        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        body = client.get(url).content.decode()
        leaf = reverse(
            "soccer:league_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        assert leaf in body
        assert "Standings" in body

    def test_league_detail_shows_per_stage_standings_link(self, client):
        t = TournamentFactory(is_public=True)
        lg = LeagueFactory(tournament=t)
        stage = StageFactory(league=lg)
        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev},
        )
        body = client.get(url).content.decode()
        stage_url = reverse(
            "soccer:stage_standings",
            kwargs={"slug": t.slug, "abbrev": lg.abbrev, "pk": stage.pk},
        )
        assert stage_url in body
