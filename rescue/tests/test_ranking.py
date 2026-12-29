"""Regression tests for Rescue ranking computation and the ranking view.

Ports the algorithm in the *current* CMS source
(``rcj-rescue-cms-1/routes/api/ranking.js``): adjustment applied on read,
per-normalization-group max-score normalization, best-N selection with a
(score, time) tiebreak, and staff-only visibility.
"""

from decimal import Decimal

import pytest

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
)
from rescue.models import RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking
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
def test_compute_ranking_mean_uses_actual_game_count_not_best_n(world):
    """A team with fewer runs than best_n still gets a correct mean (source:
    ``gameSum.normalizedScoreMean = gameSum.normalizedScore / bestRuns.length``,
    dividing by the actual selected count, not the configured N)."""
    stage = world[1]
    team = TeamFactory(league=stage.league)
    _played_run(stage=stage, team=team, score=100, normalization_group="G1")
    config = RescueRankingConfig(count_mode=RescueRankingConfig.Counting.MEAN, best_n=20)
    # a run being judged and never scored is not a run of 0 points
    _played_run(stage=stage, team=team, status=RescueRun.Status.RUNNING, score=0)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].final_score == Decimal(1)  # mean of [1.0], not 1.0/20
    assert len(rows[0].games) == 1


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
