"""The dashboard to-do counts the robots still to inspect before their next match or run."""

import datetime

import pytest

from core.models import UserPreference
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from inspection.models import Inspection, InspectionPoint
from inspection.tests.factories import (
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 6, 10, 8, 0, tzinfo=datetime.UTC)


def inspection_items(league):
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), now=NOW, leagues=[league]
    )
    return [item for item in league_todo(league, ctx=ctx) if item.step == "inspection_due"]


# clause: IN-100
def test_the_todo_counts_the_robots_not_inspected_for_their_next_match(stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    pre = InspectionPoint.objects.get(league=league, moment="before_each")
    start = NOW + datetime.timedelta(hours=2)
    match = MatchFactory(stage=stage, scheduled_start=start)
    robots = [RobotFactory(team=team, number=1) for team in (match.home_team, match.away_team)]

    (item,) = inspection_items(league)
    assert item.title == "2 robots need an inspection before their next match"
    assert item.due == start

    InspectionFactory(
        robot=robots[0], point=pre, inspection_date=NOW.date(), occasion=f"match:{match.pk}"
    )
    (item,) = inspection_items(league)
    assert item.title == "1 robot needs an inspection before their next match"

    InspectionFactory(  # open conditions are confirmed at the match, not inspected again
        robot=robots[1],
        point=pre,
        inspection_date=NOW.date(),
        occasion=f"match:{match.pk}",
        result=Inspection.Result.CONDITIONAL,
    )
    assert inspection_items(league) == []


# clause: IN-100
def test_a_robot_under_two_before_each_points_is_counted_once(stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    InspectionPointFactory(league=league, name="Weigh-in", moment="before_each")
    assert InspectionPoint.objects.filter(league=league, moment="before_each").count() == 2
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=2))
    for team in (match.home_team, match.away_team):
        RobotFactory(team=team, number=1)

    (item,) = inspection_items(league)
    assert item.title == "2 robots need an inspection before their next match"
    assert len(item.covers) == 2


def test_a_league_that_ignores_a_missing_inspection_asks_for_none(stage):
    LeagueInspectionFactory(
        league=stage.league, mode="every_game", robots_per_team=1, on_missing="ignore"
    )
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=2))
    RobotFactory(team=match.home_team, number=1)
    assert inspection_items(stage.league) == []


def test_the_todo_link_leaves_the_hubs_saved_filter_alone(stage, host_client):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=2))
    RobotFactory(team=match.home_team, number=1)
    (item,) = inspection_items(league)

    assert host_client.get(item.url).status_code == 200
    assert not UserPreference.objects.exists()
