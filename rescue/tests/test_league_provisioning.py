"""Unit tests for rescue.league_provisioning.provision_rescue_league.

View-level integration (LeagueCreateView calling this on Rescue league
creation) is covered in core/tests/test_league_views.py; this file
covers the function directly, including its idempotency guarantee.
"""

import pytest

from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueLeagueConfig

pytestmark = pytest.mark.django_db

Subleague = RescueLeagueConfig.Subleague


def _rescue_league(**overrides):
    return LeagueFactory(
        tournament=overrides.pop("tournament", None) or TournamentFactory(),
        league_type=League.Type.RESCUE,
        points_win=None,
        points_draw=None,
        points_loss=None,
        **overrides,
    )


@pytest.mark.parametrize(
    "subleague,expected_stage_type",
    [
        (Subleague.LINE, "line"),
        (Subleague.LINE_ENTRY, "line"),
        (Subleague.MAZE, "maze"),
        (Subleague.MAZE_ENTRY, "maze"),
        (Subleague.SIMULATION, "simulation"),
    ],
)
def test_provisions_main_stage_matching_subleague_discipline(subleague, expected_stage_type):
    league = _rescue_league()
    provision_rescue_league(league, subleague)

    assert league.rescue_config.subleague == subleague
    main = league.stages.get(name="Main competition")
    assert main.stage_type == expected_stage_type
    assert main.league_app == "rescue"
    assert main.order == 1


def test_provisions_technical_challenge_stage():
    league = _rescue_league()
    provision_rescue_league(league, Subleague.LINE)

    tc = league.stages.get(name="Technical Challenge")
    assert tc.stage_type == "technical_challenge"
    assert tc.league_app == "rescue"
    assert tc.order == 2


def test_creates_exactly_two_stages():
    league = _rescue_league()
    provision_rescue_league(league, Subleague.MAZE)
    assert league.stages.count() == 2


def test_is_idempotent():
    """Calling twice (e.g. a defensive retry) must not duplicate rows."""
    league = _rescue_league()
    provision_rescue_league(league, Subleague.SIMULATION)
    provision_rescue_league(league, Subleague.SIMULATION)
    assert league.stages.count() == 2
    assert RescueLeagueConfig.objects.filter(league=league).count() == 1


def test_refuses_to_change_the_subleague():
    league = _rescue_league()
    provision_rescue_league(league, Subleague.LINE)
    with pytest.raises(ValueError):
        provision_rescue_league(league, Subleague.MAZE)
    league.refresh_from_db()
    assert league.rescue_config.subleague == Subleague.LINE
    assert league.stages.get(name="Main competition").stage_type == "line"


@pytest.mark.parametrize("league_type", [League.Type.SOCCER, League.Type.ONSTAGE])
def test_refuses_non_rescue_league(league_type):
    league = LeagueFactory(league_type=league_type)
    with pytest.raises(ValueError):
        provision_rescue_league(league, Subleague.LINE)
    assert not RescueLeagueConfig.objects.filter(league=league).exists()
    assert not league.stages.exists()
