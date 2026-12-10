"""The default Rescue ranking: Line and Maze (and their Entry leagues) count the mean of the
normalized best 7 runs and weigh runs, documents and the Technical Challenge 60/20/20 until the
host saves other settings; Simulation keeps the sum of the best 20 at 80/20."""

from decimal import Decimal

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from documents.models import RankingSettings
from documents.tests.test_scoring import _scored_document
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueLeagueConfig, RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking, default_config
from rescue.ranking_overall import compute_overall, parts_of, save_weights
from rescue.technical_challenge import RescueTechnicalChallengeScore
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage, _staff

pytestmark = pytest.mark.django_db

Subleague = RescueLeagueConfig.Subleague
MEAN, SUM = RescueRankingConfig.Counting.MEAN, RescueRankingConfig.Counting.SUM


def _league(subleague=Subleague.LINE, *, challenge=True):
    """A provisioned Rescue league of ``subleague`` with teams A and B and, when asked, a
    Technical Challenge stage."""
    league = LeagueFactory(tournament=TournamentFactory(), league_type="rescue", abbrev="RL")
    provision_rescue_league(league, subleague)
    main = league.stages.get(name="Main competition")
    tc = None
    if challenge:
        tc = StageFactory(
            league=league,
            name="Technical Challenge",
            league_app="rescue",
            stage_type="technical_challenge",
            order=2,
        )
    a, b = TeamFactory(league=league, name="A"), TeamFactory(league=league, name="B")
    return league, main, tc, a, b


def _run(stage, team, score, **kwargs):
    return RescueRunFactory(
        stage=stage, team=team, score=score, status=RescueRun.Status.SCORED, **kwargs
    )


def _weights(league):
    return {part.key: part.weight for part in parts_of(league)}


@pytest.mark.parametrize("stage_type", [RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE])
def test_a_line_or_maze_stage_without_settings_counts_the_mean_of_the_normalized_best_7(
    stage_type,
):
    stage = _run_stage(stage_type=stage_type)
    team = TeamFactory(league=stage.league)
    for score in (100, 100, 100, 100, 100, 100, 100, 0):
        _run(stage, team, score, normalization_group="G1")
    rows, mode, best_n = compute_ranking(stage)
    assert (mode, best_n) == (MEAN, 7)
    assert sum(game.used for game in rows[0].games) == 7
    # The eighth run (0) is not counted: the mean of seven full runs is 1, not 7/8.
    assert rows[0].final_score == Decimal(1)


def test_a_simulation_stage_without_settings_keeps_the_sum_of_the_best_20():
    stage = _run_stage(stage_type=RESCUE_STAGE_TYPE_SIMULATION)
    team = TeamFactory(league=stage.league)
    for score in (100, 50):
        _run(stage, team, score, map=None)
    rows, mode, best_n = compute_ranking(stage)
    assert (mode, best_n) == (SUM, 20)
    assert rows[0].final_score == Decimal(150)
    config = default_config(stage)
    assert (config.count_mode, config.best_n) == (SUM, 20)


def test_saved_settings_win_over_the_default():
    stage = _run_stage()
    team = TeamFactory(league=stage.league)
    for score in (100, 50):
        _run(stage, team, score, normalization_group="G1")
    RescueRankingConfig.objects.create(stage=stage, count_mode=SUM, best_n=1)
    rows, mode, best_n = compute_ranking(stage, config=stage.rescue_ranking_config)
    assert (mode, best_n, rows[0].final_score) == (SUM, 1, Decimal(100))


@pytest.mark.parametrize(
    "subleague", [Subleague.LINE, Subleague.LINE_ENTRY, Subleague.MAZE, Subleague.MAZE_ENTRY]
)
def test_a_new_line_or_maze_league_gets_a_best_7_mean_ranking_config(subleague):
    league, main, _tc, _a, _b = _league(subleague, challenge=False)
    provision_rescue_league(league, subleague)  # a retry creates no second config
    config = RescueRankingConfig.objects.get(stage__league=league)
    assert (config.stage, config.count_mode, config.best_n) == (main, MEAN, 7)


def test_a_new_simulation_league_gets_no_ranking_config():
    league, _main, _tc, _a, _b = _league(Subleague.SIMULATION, challenge=False)
    assert not RescueRankingConfig.objects.filter(stage__league=league).exists()


@pytest.mark.parametrize(
    "subleague", [Subleague.LINE, Subleague.LINE_ENTRY, Subleague.MAZE, Subleague.MAZE_ENTRY]
)
def test_line_and_maze_weigh_runs_documents_and_the_challenge_60_20_20(subleague):
    league, main, tc, _a, _b = _league(subleague)
    assert _weights(league) == {
        f"stage:{main.pk}": Decimal(60),
        f"stage:{tc.pk}": Decimal(20),
        "documents": Decimal(20),
    }


def test_only_the_first_challenge_gets_the_default_20():
    league, _main, tc, _a, _b = _league()
    second = StageFactory(
        league=league,
        name="Technical Challenge 2",
        league_app="rescue",
        stage_type="technical_challenge",
        order=3,
    )
    weights = _weights(league)
    assert (weights[f"stage:{tc.pk}"], weights[f"stage:{second.pk}"]) == (20, 0)
    assert sum(weights.values()) == 100


def test_without_a_challenge_stage_its_share_stays_with_the_runs():
    league, main, _tc, _a, _b = _league(challenge=False)
    assert _weights(league) == {f"stage:{main.pk}": Decimal(80), "documents": Decimal(20)}


def test_simulation_keeps_80_20_with_a_challenge_at_0():
    league, main, tc, _a, _b = _league(Subleague.SIMULATION)
    assert _weights(league) == {
        f"stage:{main.pk}": Decimal(80),
        f"stage:{tc.pk}": Decimal(0),
        "documents": Decimal(20),
    }


def test_the_default_overall_counts_each_part_with_its_default_weight():
    league, main, tc, a, b = _league()
    _run(main, a, 100, normalization_group="G1")
    _run(main, b, 50, normalization_group="G1")
    _scored_document(league, "TDP", None, {a: 5, b: 10})
    RescueTechnicalChallengeScore.objects.create(stage=tc, team=a, score=10)
    RescueTechnicalChallengeScore.objects.create(stage=tc, team=b, score=20)
    rows = {row.team.name: row for row in compute_overall(league).rows}
    # A: 0.6 * 100 + 0.2 * 50 + 0.2 * 50; B: 0.6 * 50 + 0.2 * 100 + 0.2 * 100.
    assert rows["A"].total == Decimal(80)
    assert rows["B"].total == Decimal(70)


def test_the_weights_stay_configurable_and_must_add_up_to_100():
    league, main, tc, _a, _b = _league()
    post = {
        f"weight_stage:{main.pk}": "50",
        f"weight_stage:{tc.pk}": "20",
        "weight_documents": "20",
    }
    assert "100" in save_weights(league, post)
    assert not RankingSettings.objects.filter(league=league).exists()
    assert _weights(league)[f"stage:{main.pk}"] == 60
    assert save_weights(league, {**post, "weight_documents": "30"}) is None
    assert _weights(league) == {
        f"stage:{main.pk}": Decimal(50),
        f"stage:{tc.pk}": Decimal(20),
        "documents": Decimal(30),
    }


def test_the_runs_tab_shows_the_default_counting_of_an_unsaved_stage(client):
    stage = _run_stage(stage_type=RESCUE_STAGE_TYPE_MAZE)
    tournament = stage.league.tournament
    client.force_login(_staff(tournament, "rescue.committee"))
    response = client.get(reverse("rescue:ranking_runs", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    (item,) = response.context["cards"][0]["stages"]
    assert (item["form"]["count_mode"].value(), item["form"]["best_n"].value()) == (MEAN, 7)
    assert item["mean"] is True and item["best_n"] == 7
