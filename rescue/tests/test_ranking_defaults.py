"""The default Rescue ranking: Line and Maze (and their Entry leagues) count the mean of the
normalized best 7 runs and weigh runs, documents and the Technical Challenge 60/20/20 until the
host saves other settings; Simulation keeps the sum of the best 20 at 80/20."""

from decimal import Decimal

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from documents.graphs import library, overall
from documents.models import RankingSettings
from documents.tests.scoring_helpers import _scored_document, fit_graph
from rescue.constants import (
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueLeagueConfig, RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking, default_config
from rescue.ranking_overall import compute_overall
from rescue.technical_challenge import RescueTechnicalChallengeScore
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage, _staff
from tests.world import module_world

pytestmark = pytest.mark.django_db

Subleague = RescueLeagueConfig.Subleague
MEAN, SUM = RescueRankingConfig.Counting.MEAN, RescueRankingConfig.Counting.SUM


def build_tournament():
    return TournamentFactory()


world = module_world(build_tournament)


def _league(world, subleague=Subleague.LINE, *, challenge=True, abbrev="RL"):
    """A provisioned Rescue league of ``subleague`` in the module's tournament with teams A and B
    and, when asked, a Technical Challenge stage."""
    league = LeagueFactory(
        tournament=world,
        league_type="rescue",
        abbrev=abbrev,
        catalog_key=f"rescue_{subleague}",
    )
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
    graph = overall.graph_of(league)
    weights = next(n for n in graph["nodes"] if n["type"] == "weighted")
    return {e["key"]: int(e["weight"]) for e in weights["settings"]["entries"] if int(e["weight"])}


def test_a_stage_without_settings_counts_by_its_type_and_saved_settings_win(world):
    league = LeagueFactory(tournament=world, league_type="rescue", abbrev="RC")
    team = TeamFactory(league=league)
    for stage_type in (RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE):
        stage = _run_stage(world, stage_type=stage_type, league=league)
        for score in (100, 100, 100, 100, 100, 100, 100, 0):
            _run(stage, team, score, normalization_group="G1")
        rows, mode, best_n = compute_ranking(stage)
        assert (mode, best_n) == (MEAN, 7), stage_type
        assert sum(game.used for game in rows[0].games) == 7
        # The eighth run (0) is not counted: the mean of seven full runs is 1, not 7/8.
        assert rows[0].final_score == Decimal(1)

    stage = _run_stage(world, stage_type=RESCUE_STAGE_TYPE_SIMULATION, league=league)
    for score in (100, 50):
        _run(stage, team, score, map=None)
    rows, mode, best_n = compute_ranking(stage)
    assert (mode, best_n) == (SUM, 20)
    assert rows[0].final_score == Decimal(150)
    config = default_config(stage)
    assert (config.count_mode, config.best_n) == (SUM, 20)

    line = _run_stage(world, league=league)
    for score in (100, 50):
        _run(line, team, score, normalization_group="G2")
    RescueRankingConfig.objects.create(stage=line, count_mode=SUM, best_n=1)
    rows, mode, best_n = compute_ranking(line, config=line.rescue_ranking_config)
    assert (mode, best_n, rows[0].final_score) == (SUM, 1, Decimal(100))


def test_the_default_overall_weights_follow_the_league_and_its_challenges(world):
    for n, subleague in enumerate(
        [Subleague.LINE, Subleague.LINE_ENTRY, Subleague.MAZE, Subleague.MAZE_ENTRY]
    ):
        league, *_ = _league(world, subleague, abbrev=f"A{n}")
        assert _weights(league) == {"run_1": 60, "challenge_1": 20, "documents": 20}, subleague
    for n, (subleague, challenge) in enumerate(
        [(Subleague.LINE, False), (Subleague.SIMULATION, True)]
    ):
        league, *_ = _league(world, subleague, challenge=challenge, abbrev=f"B{n}")
        assert _weights(league) == {"run_1": 80, "documents": 20}, subleague

    league, _main, tc, _a, _b = _league(world, abbrev="C0")  # only the first challenge gets 20
    StageFactory(
        league=league,
        name="Technical Challenge 2",
        league_app="rescue",
        stage_type="technical_challenge",
        order=3,
    )
    graph = overall.graph_of(league)
    first = next(n for n in graph["nodes"] if n["id"] == "challenge_1")
    assert first["settings"]["part"] == f"stage:{tc.pk}"
    assert _weights(league)["challenge_1"] == 20

    # a custom weighting stays when a challenge is bound
    league, *_ = _league(world, abbrev="C1")
    graph = RankingSettings.objects.get(league=league).scoring_graph
    weights = next(n for n in graph.definition["nodes"] if n["type"] == "weighted")
    for entry in weights["settings"]["entries"]:
        entry["weight"] = {"run_1": "70", "documents": "30"}.get(entry["key"], "0")
    graph.save()
    assert _weights(league) == {"run_1": 70, "documents": 30}


def test_the_default_overall_counts_each_part_with_its_default_weight(world):
    league, main, tc, a, b = _league(world)
    _run(main, a, 100, normalization_group="G1")
    _run(main, b, 50, normalization_group="G1")
    _scored_document(league, "TDP", {a: 5, b: 10})
    fit_graph(league)
    RescueTechnicalChallengeScore.objects.create(stage=tc, team=a, score=10)
    RescueTechnicalChallengeScore.objects.create(stage=tc, team=b, score=20)
    rows = {row.team.name: row for row in compute_overall(league).rows}
    # A: 0.6 * 100 + 0.2 * 50 + 0.2 * 50; B: 0.6 * 50 + 0.2 * 100 + 0.2 * 100.
    assert rows["A"].total == Decimal(80)
    assert rows["B"].total == Decimal(70)


def test_binding_a_new_challenge_preserves_custom_graph_weights():
    league, *_ = _league()
    graph = RankingSettings.objects.get(league=league).scoring_graph
    weights = next(n for n in graph.definition["nodes"] if n["type"] == "weighted")
    for entry in weights["settings"]["entries"]:
        entry["weight"] = {"run_1": "70", "documents": "30"}.get(entry["key"], "0")
    graph.save()
    assert _weights(league) == {"run_1": 70, "documents": 30}


def _challenge(league):
    return StageFactory(
        league=league,
        name="Technical Challenge",
        league_app="rescue",
        stage_type="technical_challenge",
        order=2,
    )


def test_a_stock_graph_gives_the_challenge_its_20_once_both_stages_exist(world):
    league, _main, _tc, a, b = _league(world, challenge=False, abbrev="D0")  # before it exists
    _scored_document(league, "TDP", {a: 5, b: 10})
    library.update_from_library(league)
    stored = RankingSettings.objects.get(league=league).scoring_graph.definition
    assert "run#1" not in str(stored) and "document#1" not in str(stored)
    _challenge(league)
    assert _weights(league) == {"run_1": 60, "challenge_1": 20, "documents": 20}

    # stored with only the challenge: it gets 20 once the run stage exists
    league = LeagueFactory(
        tournament=world, league_type="rescue", abbrev="D1", catalog_key="rescue_line"
    )
    _challenge(league)
    library.update_from_library(league)
    assert "challenge#1" not in str(
        RankingSettings.objects.get(league=league).scoring_graph.definition
    )
    StageFactory(league=league, name="Main", league_app="rescue", stage_type=RESCUE_STAGE_TYPE_LINE)
    assert _weights(league) == {"run_1": 60, "challenge_1": 20, "documents": 20}

    # rewired around its weights: the graph keeps them when the challenge is added
    league, *_ = _league(world, challenge=False, abbrev="D2")
    graph = library.update_from_library(league)
    weights = next(n for n in graph.definition["nodes"] if n["type"] == "weighted")["id"]
    graph.definition["links"] = [
        link
        for link in graph.definition["links"]
        if not (link["to"]["node"] == weights and "challenge" in link["from"]["node"])
    ]
    graph.save()
    _challenge(league)
    assert _weights(league) == {"run_1": 80, "documents": 20}


def test_the_runs_tab_shows_the_default_counting_of_an_unsaved_stage(client):
    stage = _run_stage(stage_type=RESCUE_STAGE_TYPE_MAZE)
    tournament = stage.league.tournament
    client.force_login(_staff(tournament, "rescue.committee"))
    response = client.get(reverse("rescue:ranking_runs", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    (item,) = response.context["cards"][0]["stages"]
    assert (item["form"]["count_mode"].value(), item["form"]["best_n"].value()) == (MEAN, 7)
    assert item["mean"] is True and item["best_n"] == 7
