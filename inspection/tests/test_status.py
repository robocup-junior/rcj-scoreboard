"""The Inspections tab's rows and Due today."""

import datetime

import pytest

from core.models import League, tournament_tz
from core.tests.factories import LeagueFactory, TeamFactory
from inspection import status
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


def today(tournament):
    return NOW.astimezone(tournament_tz(tournament)).date()


def due_today(tournament, sports):
    """The rows of ``sports`` with a point due today, as the hub lists them."""
    leagues = League.objects.filter(tournament=tournament, league_type__in=sports)
    return status.select(
        status.rows(tournament, list(leagues.order_by("order", "name")), now=NOW), due=True
    )


def names(rows):
    return [row.team.name for row in rows]


def test_due_today_lists_once_never_passed_daily_not_done_and_next_occasion(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    morning = InspectionPointFactory(league=league, name="Morning", moment="daily")
    pre = InspectionPointFactory(league=league, name="Pre-match", moment="before_each")
    once = InspectionPoint.objects.get(league=league, moment="once")
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=2))
    done = match.home_team
    day = today(tournament)
    robot = RobotFactory(team=done, number=1)
    InspectionFactory(robot=robot, point=once, inspection_date=day)
    InspectionFactory(robot=robot, point=morning, inspection_date=day)
    InspectionFactory(robot=robot, point=pre, inspection_date=day, occasion=f"match:{match.pk}")
    never = match.away_team
    yesterday = TeamFactory(league=league, name="Yesterday")
    old = RobotFactory(team=yesterday, number=1)
    InspectionFactory(robot=old, point=once, inspection_date=day - datetime.timedelta(days=1))

    rows = due_today(tournament, ["soccer"])

    assert {(row.team.name, row.point.name) for row in rows} == {
        (never.name, "Check-in"),
        (never.name, "Morning"),
        (never.name, "Pre-match"),
        ("Yesterday", "Morning"),
    }  # the team with all three done has no row
    by_key = {(row.team.name, row.point.name): row for row in rows}
    never_row = by_key[(never.name, "Check-in")]
    assert never_row.status == "missing"
    assert never_row.next_occasion.key == f"match:{match.pk}"
    assert "at" in never_row.next_occasion.label


def test_before_each_is_due_only_when_the_next_occasion_is_today(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Tomorrow"),
        scheduled_start=NOW + datetime.timedelta(days=2),
    )
    assert names(due_today(tournament, ["soccer"])) == []


def test_an_open_conditional_is_due_and_a_cleared_one_is_not(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    point = InspectionPoint.objects.get(league=league)
    open_team = TeamFactory(league=league, name="Open")
    cleared_team = TeamFactory(league=league, name="Cleared")
    day = today(tournament)
    InspectionFactory(
        robot=RobotFactory(team=open_team, number=1),
        point=point,
        inspection_date=day,
        result=Inspection.Result.CONDITIONAL,
    )
    InspectionFactory(
        robot=RobotFactory(team=cleared_team, number=1),
        point=point,
        inspection_date=day,
        result=Inspection.Result.CONDITIONAL,
        cleared_at=NOW,
        cleared_how="committee",
    )
    rows = due_today(tournament, ["soccer"])
    assert names(rows) == ["Open"]
    assert rows[0].status == "conditional"


def test_due_today_sorted_by_next_occasion_then_team(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="daily", robots_per_team=1)
    late = TeamFactory(league=league, name="Alpha")
    early_b = TeamFactory(league=league, name="Bravo")
    early_a = TeamFactory(league=league, name="Charlie")
    none = TeamFactory(league=league, name="Aardvark")
    soon = NOW + datetime.timedelta(hours=1)
    other = TeamFactory(league=league, name="Other")  # opponent only; has no match times
    MatchFactory(
        stage=stage,
        home_team=late,
        away_team=other,
        scheduled_start=soon + datetime.timedelta(hours=3),
    )
    MatchFactory(
        stage=stage,
        home_team=early_b,
        away_team=TeamFactory(league=league, name="X1"),
        scheduled_start=soon,
    )
    MatchFactory(
        stage=stage,
        home_team=early_a,
        away_team=TeamFactory(league=league, name="X2"),
        scheduled_start=soon,
    )
    rows = due_today(tournament, ["soccer"])
    ordered = [n for n in names(rows) if n in {"Alpha", "Bravo", "Charlie", "Aardvark"}]
    assert ordered == ["Bravo", "Charlie", "Alpha", "Aardvark"]
    assert none.name in names(rows)


def test_league_without_points_not_listed(tournament, stage):
    LeagueInspectionFactory(league=stage.league, mode=None)
    TeamFactory(league=stage.league)
    other = LeagueFactory(tournament=tournament, abbrev="NP", name="No points")
    TeamFactory(league=other)
    assert due_today(tournament, ["soccer"]) == []
    assert status.rows(tournament, [stage.league, other], now=NOW) == []


def test_rescue_has_no_next_occasion_but_daily_still_works(tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueInspectionFactory(league=rescue, mode="daily", robots_per_team=1)
    team = TeamFactory(league=rescue, name="Robo")
    rows = due_today(tournament, ["rescue"])
    assert names(rows) == ["Robo"]
    assert rows[0].next_occasion is None and rows[0].single_robot
    InspectionFactory(
        robot=RobotFactory(team=team, number=1),
        point=InspectionPoint.objects.get(league=rescue),
        inspection_date=today(tournament),
    )
    assert due_today(tournament, ["rescue"]) == []


def _queries(tournament, league):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as ctx:
        rows = status.rows(tournament, [league], now=NOW)
    return len(ctx), rows


def test_the_queries_do_not_grow_with_the_teams_soccer(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    InspectionPointFactory(league=league, name="Pre-match", moment="before_each")

    def add_teams(count):
        for number in range(count):
            team = TeamFactory(league=league)
            MatchFactory(
                stage=stage,
                home_team=team,
                away_team=TeamFactory(league=league),
                scheduled_start=NOW + datetime.timedelta(hours=1 + number),
            )
            robot = RobotFactory(team=team, number=1)
            InspectionFactory(robot=robot, inspection_date=today(tournament))

    add_teams(3)
    few, rows = _queries(tournament, league)
    assert len({row.team.pk for row in rows}) == 6 and all(row.next_occasion for row in rows)
    add_teams(9)
    many, rows = _queries(tournament, league)
    assert len({row.team.pk for row in rows}) == 24
    assert many == few
