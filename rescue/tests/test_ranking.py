"""Regression tests for Rescue ranking computation and the ranking view.

Ports the algorithm in the *current* CMS source
(``rcj-rescue-cms-1/routes/api/ranking.js``): adjustment applied on read,
per-normalization-group max-score normalization, best-N selection with a
(score, time) tiebreak, and staff-only visibility.
"""

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import (
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from rescue.constants import RESCUE_APP_LABEL
from rescue.models import RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking, effective_score
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage, _staff
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a Line stage and a committee member."""
    tournament = TournamentFactory(is_public=False)
    return tournament, _run_stage(tournament), _staff(tournament, "rescue.committee")


world = module_world(build_world)


def _stage_ranking_url(tournament, league, stage):
    from django.urls import reverse

    return reverse(
        "rescue:stage_ranking",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _played_run(**kwargs):
    kwargs.setdefault("status", RescueRun.Status.SCORED)
    return RescueRunFactory(**kwargs)


# ---------------------------------------------------------------------------
# effective_score / compute_ranking (pure service)
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_effective_score_applies_adjustment_percentage():
    run = RescueRun(score=100, adjustment=10)
    assert effective_score(run) == Decimal(110)

    run = RescueRun(score=100, adjustment=-25)
    assert effective_score(run) == Decimal(75)

    run = RescueRun(score=50, adjustment=0)
    assert effective_score(run) == Decimal(50)


@pytest.mark.sweep
def test_compute_ranking_sum_of_best_n_uses_only_the_top_n_runs(world):
    stage = world[1]
    team = TeamFactory(league=stage.league)
    _played_run(stage=stage, team=team, score=10, adjustment=0)
    _played_run(stage=stage, team=team, score=30, adjustment=0)
    _played_run(stage=stage, team=team, score=20, adjustment=0)
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.SUM, best_n=2)

    rows, mode, best_n = compute_ranking(stage, config=config)
    assert mode == RescueRankingConfig.Counting.SUM
    assert best_n == 2
    assert len(rows) == 1
    row = rows[0]
    assert row.final_score == Decimal(50)  # 30 + 20, the 10 is dropped
    used = [g for g in row.games if g.used]
    assert len(used) == 2
    assert {int(g.effective_score) for g in used} == {30, 20}


@pytest.mark.sweep
def test_compute_ranking_breaks_score_ties_by_faster_time(world):
    stage = world[1]
    team = TeamFactory(league=stage.league)
    slow = _played_run(stage=stage, team=team, score=50, time_seconds=120)
    fast = _played_run(stage=stage, team=team, score=50, time_seconds=60)
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.SUM, best_n=1)

    rows, _, _ = compute_ranking(stage, config=config)
    used_run = next(g.run for g in rows[0].games if g.used)
    assert used_run.pk == fast.pk
    assert used_run.pk != slow.pk


def test_teams_with_the_same_score_and_time_share_a_place_in_a_stage(world):
    stage = world[1]
    for name, score in (("A", 50), ("B", 50), ("C", 40)):
        team = TeamFactory(league=stage.league, name=name)
        _played_run(stage=stage, team=team, score=score, time_seconds=60)
    rows, _, _ = compute_ranking(stage)
    assert [(r.final_score, r.rank) for r in rows] == [(1, 1), (1, 1), (Decimal("0.8"), 3)]


@pytest.mark.sweep
def test_compute_ranking_applies_adjustment_before_ranking(world):
    stage = world[1]
    team_a = TeamFactory(league=stage.league, name="A")
    team_b = TeamFactory(league=stage.league, name="B")
    _played_run(stage=stage, team=team_a, score=100, adjustment=0)  # effective 100
    _played_run(stage=stage, team=team_b, score=100, adjustment=-50)  # effective 50
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.SUM, best_n=1)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].team == team_a
    assert rows[0].final_score == Decimal(100)
    assert rows[1].team == team_b
    assert rows[1].final_score == Decimal(50)


@pytest.mark.sweep
def test_compute_ranking_normalized_mode_scales_by_group_max(world):
    stage = world[1]
    team_a = TeamFactory(league=stage.league, name="A")
    team_b = TeamFactory(league=stage.league, name="B")
    # Group "G1": max score is 200 (team_a). team_b's 100 normalizes to 0.5.
    _played_run(stage=stage, team=team_a, score=200, normalization_group="G1")
    _played_run(stage=stage, team=team_b, score=100, normalization_group="G1")
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.MEAN, best_n=5)

    rows, mode, _ = compute_ranking(stage, config=config)
    assert mode == RescueRankingConfig.Counting.MEAN
    row_a = next(r for r in rows if r.team == team_a)
    row_b = next(r for r in rows if r.team == team_b)
    assert row_a.final_score == Decimal(1)
    assert row_b.final_score == Decimal("0.5")


@pytest.mark.sweep
def test_compute_ranking_normalized_group_max_is_zero_normalizes_to_zero(world):
    stage = world[1]
    team = TeamFactory(league=stage.league)
    _played_run(stage=stage, team=team, score=0, normalization_group="G1")
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.MEAN, best_n=5)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].final_score == Decimal(0)


@pytest.mark.sweep
def test_compute_ranking_mean_uses_actual_game_count_not_best_n(world):
    """A team with fewer runs than best_n still gets a correct mean (source:
    ``gameSum.normalizedScoreMean = gameSum.normalizedScore / bestRuns.length``,
    dividing by the actual selected count, not the configured N)."""
    stage = world[1]
    team = TeamFactory(league=stage.league)
    _played_run(stage=stage, team=team, score=100, normalization_group="G1")
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.MEAN, best_n=20)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].final_score == Decimal(1)  # mean of [1.0], not 1.0/20


@pytest.mark.sweep
def test_compute_ranking_excludes_runs_without_a_team(world):
    stage = world[1]
    _played_run(stage=stage, team=None, score=999)
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.SUM, best_n=1)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows == []


@pytest.mark.sweep
def test_ranking_config_rejects_non_run_stage():
    stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="technical_challenge")
    config = RescueRankingConfig(stage=stage)
    with pytest.raises(ValidationError):
        config.full_clean()


@pytest.mark.sweep
def test_compute_ranking_counts_played_runs_and_ignores_unplayed_ones(world):
    stage = world[1]
    team = TeamFactory(league=stage.league)
    _played_run(stage=stage, team=team, score=100, normalization_group="G1")
    _played_run(
        stage=stage,
        team=team,
        score=0,
        normalization_group="G1",
        status=RescueRun.Status.PENDING,
    )
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.MEAN, best_n=5)
    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].final_score == Decimal(1)
    assert len(rows[0].games) == 1

    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.SUM, best_n=5)
    for status in (RescueRun.Status.RUNNING, RescueRun.Status.SCORED, RescueRun.Status.SIGNED):
        other = TeamFactory(league=stage.league)
        _played_run(stage=stage, team=other, score=40, status=status)
        rows, _, _ = compute_ranking(stage, config=config)
        assert next(r for r in rows if r.team == other).final_score == Decimal(40), status


# ---------------------------------------------------------------------------
# RescueRankingView and its print view
# ---------------------------------------------------------------------------


def _stage_ranking_print_url(tournament, league, stage):
    from django.urls import reverse

    return reverse(
        "rescue:stage_ranking_print",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def test_the_ranking_page_and_its_print_view_list_the_standings_for_the_committee(client, world):
    tournament, stage, committee = world
    team = TeamFactory(league=stage.league, name="Alpha")
    _played_run(stage=stage, team=team, score=50)
    client.force_login(committee)
    for url in (
        _stage_ranking_url(tournament, stage.league, stage),
        _stage_ranking_print_url(tournament, stage.league, stage),
    ):
        resp = client.get(url)
        assert resp.status_code == 200
        assert b"Alpha" in resp.content
