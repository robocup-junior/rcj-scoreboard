"""What a league's ``on_missing`` makes of a team without its inspection at a match."""

import pytest

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, make_rescue_league
from inspection import points
from inspection.models import LeagueInspection
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
)
from soccer.inspection_gate import KIND
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league),
        away_team=TeamFactory(league=stage.league),
    )


def test_the_gate_follows_the_leagues_points_and_on_missing(match):
    """Slow on purpose: one match serves the league without points, and the block, warn and
    ignore settings, changed in turn."""
    league = match.stage.league
    setup = LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    assert KIND.blocks([match]) == {}, "a league without points has no gate"

    InspectionPointFactory(league=league, name="Entry", moment="before_each")
    home, away = KIND.block(match)  # on_missing block is the default
    assert home.blocked and away.blocked

    setup.on_missing = LeagueInspection.OnMissing.WARN
    setup.save()
    blocks = KIND.block(match)
    assert blocks and not any(block.blocked for block in blocks)
    assert all(block.warns and "cannot play" not in block.message for block in blocks)
    assert all("blocked" not in block.label.lower() for block in blocks)

    setup.on_missing = LeagueInspection.OnMissing.IGNORE
    setup.save()
    assert KIND.block(match) == []


@pytest.mark.sweep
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


def test_on_missing_ignore_keeps_the_status_and_mode_but_never_blocks(match, client):
    from django.urls import reverse

    from inspection.service import team_inspection_statuses
    from inspection.tests.factories import InspectionFactory, RobotFactory
    from soccer.tests.referee_api_helpers import mint_scorer_token

    setup = LeagueInspectionFactory(
        league=match.stage.league, mode="daily", robots_per_team=1, on_missing="ignore"
    )
    robot = RobotFactory(team=match.home_team, number=1)
    clearances = KIND.clearances([match])
    home, away = clearances[(match.pk, "home")], clearances[(match.pk, "away")]
    InspectionFactory(robot=robot, inspection_date=home.date)

    clearances = KIND.clearances([match])
    home, away = clearances[(match.pk, "home")], clearances[(match.pk, "away")]
    assert (home.mode, home.status, away.status) == ("daily", "ok", "missing")
    assert home.can_play and away.can_play  # nothing is enforced for either
    assert not (away.blocked or away.warns) and away.cant_play == () and away.label == ""
    assert KIND.block(match) == []
    teams_page = team_inspection_statuses(
        [(match.home_team.pk, home.date), (match.away_team.pk, home.date)],
        {match.home_team.pk: setup, match.away_team.pk: setup},
    )
    assert teams_page == {
        (match.home_team.pk, home.date): "ok",
        (match.away_team.pk, home.date): "missing",
    }

    _token, raw, _ = mint_scorer_token(match)
    body = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}").json()
    assert body["inspection_mode"] == "daily"
    assert body["home_inspection_status"] == "ok" and body["away_inspection_status"] == "missing"
    assert [r["robot"] for r in body["home_inspection_robots"]] == [1]
    assert body["blocked"] is False and body["block_message"] == ""
    assert body["home_can_play"] is True and body["away_can_play"] is True
