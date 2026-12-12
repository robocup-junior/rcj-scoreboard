"""Ticking a Rescue league in the catalog picker (the setup wizard's Leagues step) provisions its
sub-league and Main competition and saves no ranking config: Line, Line Entry, Maze and Maze
Entry rank by the mean of the best 7 at 60/20/20 once a Technical Challenge is added, and
Simulation by the sum of the best 20."""

from decimal import Decimal

import pytest
from django.urls import reverse

from core.setup import wizard
from core.tests.factories import StageFactory
from rescue.models import RescueRankingConfig
from rescue.ranking import ranking_config
from rescue.ranking_overall import parts_of

pytestmark = pytest.mark.django_db


def _url(tournament):
    return reverse("tournament:league_select", kwargs={"slug": tournament.slug})


@pytest.fixture(autouse=True)
def _wizard_runs(tournament):
    wizard.enable(tournament)


@pytest.mark.parametrize(
    ("abbrev", "subleague"),
    [("RL", "line"), ("RLE", "line_entry"), ("RM", "maze"), ("RME", "maze_entry")],
)
def test_ticking_line_or_maze_ranks_by_the_best_7_at_60_20_20(
    host_client, tournament, abbrev, subleague
):
    assert host_client.post(_url(tournament), {"leagues": [abbrev]}).status_code == 302
    league = tournament.leagues.get()
    assert league.rescue_config.subleague == subleague
    assert not RescueRankingConfig.objects.filter(stage__league=league).exists()
    main = league.stages.get(name="Main competition")
    config = ranking_config(main)
    assert (config.count_mode, config.best_n) == ("mean", 7)
    challenge = StageFactory(
        league=league,
        name="Technical Challenge",
        league_app="rescue",
        stage_type="technical_challenge",
        order=2,
    )
    assert {part.key: part.weight for part in parts_of(league)} == {
        f"stage:{main.pk}": Decimal(60),
        f"stage:{challenge.pk}": Decimal(20),
        "documents": Decimal(20),
    }


def test_ticking_simulation_keeps_the_simulation_defaults(host_client, tournament):
    host_client.post(_url(tournament), {"leagues": ["RSIM"]})
    league = tournament.leagues.get()
    assert league.rescue_config.subleague == "simulation"
    assert not RescueRankingConfig.objects.filter(stage__league=league).exists()
    config = ranking_config(league.stages.get(name="Main competition"))
    assert (config.count_mode, config.best_n) == ("sum", 20)
