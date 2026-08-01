"""Unit tests for rescue.league_provisioning.provision_default_stages.

View-level integration (LeagueCreateView calling this on Rescue league
creation) is covered in core/tests/test_league_views.py; this file
covers the function directly, including its idempotency guarantee.
"""

import pytest

from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory
from rescue.league_provisioning import provision_default_stages

pytestmark = pytest.mark.django_db


def _rescue_league(subleague, **overrides):
    return LeagueFactory(
        tournament=overrides.pop("tournament", None) or TournamentFactory(),
        league_type=League.Type.RESCUE,
        rescue_subleague=subleague,
        points_win=None,
        points_draw=None,
        points_loss=None,
        **overrides,
    )


@pytest.mark.parametrize(
    "subleague,expected_stage_type",
    [
        (League.RescueSubleague.LINE, "line"),
        (League.RescueSubleague.LINE_ENTRY, "line"),
        (League.RescueSubleague.MAZE, "maze"),
        (League.RescueSubleague.MAZE_ENTRY, "maze"),
        (League.RescueSubleague.SIMULATION, "simulation"),
    ],
)
def test_provisions_main_stage_matching_subleague_discipline(subleague, expected_stage_type):
    league = _rescue_league(subleague)
    provision_default_stages(league)

    main = league.stages.get(name="Main competition")
    assert main.stage_type == expected_stage_type
    assert main.league_app == "rescue"
    assert main.order == 1


def test_provisions_technical_challenge_stage():
    league = _rescue_league(League.RescueSubleague.LINE)
    provision_default_stages(league)

    tc = league.stages.get(name="Technical Challenge")
    assert tc.stage_type == "technical_challenge"
    assert tc.league_app == "rescue"
    assert tc.order == 2


def test_creates_exactly_two_stages():
    league = _rescue_league(League.RescueSubleague.MAZE)
    provision_default_stages(league)
    assert league.stages.count() == 2


def test_is_idempotent_per_stage_name():
    """Calling twice (e.g. a defensive retry) must not duplicate rows --
    get_or_create is keyed on (league, name)."""
    league = _rescue_league(League.RescueSubleague.SIMULATION)
    provision_default_stages(league)
    provision_default_stages(league)
    assert league.stages.count() == 2
