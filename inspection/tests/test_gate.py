"""What a league's ``on_missing`` makes of a team without its inspection at a match."""

import pytest

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, make_rescue_league
from inspection import points
from inspection.models import LeagueInspection
from inspection.tests.factories import ChecklistTemplateFactory, LeagueInspectionFactory
from soccer.inspection_gate import match_block, match_blocks
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league),
        away_team=TeamFactory(league=stage.league),
    )


def test_league_without_points_has_no_gate(match):
    LeagueInspectionFactory(league=match.stage.league, mode=None)
    assert match_blocks([match]) == {}


def test_on_missing_ignore_has_no_gate(match):
    LeagueInspectionFactory(league=match.stage.league, mode="every_game", on_missing="ignore")
    assert match_block(match) == []


def test_on_missing_block_blocks(match):
    LeagueInspectionFactory(league=match.stage.league, mode="every_game", robots_per_team=1)
    home, away = match_block(match)
    assert home.blocked and away.blocked


def test_on_missing_warn_does_not_block(match):
    LeagueInspectionFactory(
        league=match.stage.league, mode="every_game", robots_per_team=1, on_missing="warn"
    )
    blocks = match_block(match)
    assert blocks and not any(block.blocked for block in blocks)
    assert all(block.warns and "cannot play" not in block.message for block in blocks)
    assert all("blocked" not in block.label.lower() for block in blocks)


def test_defaults_soccer_block_rescue_warn():
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament)
    rescue = make_rescue_league(tournament)
    for league in (soccer, rescue):
        checklist = ChecklistTemplateFactory(tournament=tournament, sport=league.league_type)
        points.add_point(league, name="Check-in", moment="once", checklist_id=checklist.pk)
    assert LeagueInspection.objects.filter(league=soccer).values_list(
        "robots_per_team", "on_missing"
    ).get() == (2, "block")
    assert LeagueInspection.objects.filter(league=rescue).values_list(
        "robots_per_team", "on_missing"
    ).get() == (1, "warn")
