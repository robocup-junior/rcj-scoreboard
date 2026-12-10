"""Ticking a Rescue league in the catalog picker (the setup wizard's Leagues step) provisions it
whole, in one transaction: the league, its sub-league, its Main competition and, for Line, Line
Entry, Maze and Maze Entry, the best-7 ranking that weighs 60/20/20 once a Technical Challenge is
added."""

from decimal import Decimal

import pytest
from django.db import IntegrityError
from django.urls import reverse

from core.setup import wizard
from core.tests.factories import StageFactory
from rescue.models import RescueRankingConfig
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
def test_ticking_line_or_maze_provisions_the_best_7_ranking_at_60_20_20(
    host_client, tournament, abbrev, subleague
):
    assert host_client.post(_url(tournament), {"leagues": [abbrev]}).status_code == 302
    league = tournament.leagues.get()
    assert league.rescue_config.subleague == subleague
    main = league.stages.get(name="Main competition")
    config = RescueRankingConfig.objects.get(stage__league=league)
    assert (config.stage, config.count_mode, config.best_n) == (main, "mean", 7)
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


def test_a_failed_provisioning_creates_nothing(host_client, tournament, monkeypatch):
    """The league, its sub-league, its stage and its ranking config are one transaction: when
    the ranking config fails, the league is not left half made."""

    def fail(stage):
        raise IntegrityError("ranking config")

    monkeypatch.setattr("rescue.league_provisioning.default_config", fail)
    response = host_client.post(_url(tournament), {"leagues": ["RL"]})
    assert response.status_code == 200
    assert not tournament.leagues.exists()
    assert not RescueRankingConfig.objects.exists()
