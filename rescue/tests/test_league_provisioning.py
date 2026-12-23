"""Unit tests for rescue.league_provisioning.provision_rescue_league.

View-level integration (LeagueCreateView calling this on Rescue league
creation) is covered in core/tests/test_league_views.py; this file
covers the function directly, including its idempotency guarantee.
"""

import pytest

from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueLeagueConfig, RescueRankingConfig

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


@pytest.mark.sweep
def test_provisions_only_the_main_stage_once():
    league = _rescue_league()
    provision_rescue_league(league, Subleague.LINE)
    provision_rescue_league(league, Subleague.LINE)

    assert list(league.stages.values_list("name", "stage_type", "league_app", "order")) == [
        ("Main competition", "line", "rescue", 1)
    ]


@pytest.mark.sweep
def test_saves_no_ranking_config():
    """The rules defaults apply until a host saves settings, so the league's "Ranking settings"
    to-do item stays open."""
    league = _rescue_league()
    provision_rescue_league(league, Subleague.LINE)
    assert not RescueRankingConfig.objects.filter(stage__league=league).exists()


def test_refuses_to_change_the_subleague():
    league = _rescue_league()
    provision_rescue_league(league, Subleague.LINE)
    with pytest.raises(ValueError):
        provision_rescue_league(league, Subleague.MAZE)
    league.refresh_from_db()
    assert league.rescue_config.subleague == Subleague.LINE
    assert league.stages.get(name="Main competition").stage_type == "line"


@pytest.mark.parametrize("league_type", [League.Type.SOCCER])
def test_refuses_non_rescue_league(league_type):
    league = LeagueFactory(league_type=league_type)
    with pytest.raises(ValueError):
        provision_rescue_league(league, Subleague.LINE)
    assert not RescueLeagueConfig.objects.filter(league=league).exists()
    assert not league.stages.exists()
