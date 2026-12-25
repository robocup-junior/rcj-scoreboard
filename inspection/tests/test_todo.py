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
from tests.helpers import change

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 6, 10, 8, 0, tzinfo=datetime.UTC)


def inspection_items(league):
    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), now=NOW, leagues=[league]
    )
    return [item for item in league_todo(league, ctx=ctx) if item.step == "inspection_due"]


# clause: IN-100
def test_the_todo_counts_the_robots_not_inspected_for_their_next_match(stage, host_client):
    """Slow on purpose: one league and match serve the count, the duplicate point, the ignore
    setting and the link, each step starting from the state the one before left."""
    league = stage.league
    setup = LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    pre = InspectionPoint.objects.get(league=league, moment="before_each")
    start = NOW + datetime.timedelta(hours=2)
    match = MatchFactory(stage=stage, scheduled_start=start)
    robots = [RobotFactory(team=team, number=1) for team in (match.home_team, match.away_team)]

    (item,) = inspection_items(league)
    assert item.title == "2 robots need an inspection before their next match"
    assert item.due == start

    # A league that ignores a missing inspection asks for none.
    change(setup, on_missing="ignore")
    assert inspection_items(league) == []
    change(setup, on_missing="block")

    # A robot under two before-each points is counted once.
    extra = InspectionPointFactory(league=league, name="Weigh-in", moment="before_each")
    assert InspectionPoint.objects.filter(league=league, moment="before_each").count() == 2
    (item,) = inspection_items(league)
    assert item.title == "2 robots need an inspection before their next match"
    assert len(item.covers) == 2

    # The link leaves the hub's saved filter alone.
    assert host_client.get(item.url).status_code == 200
    assert not UserPreference.objects.exists()
    extra.delete()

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
