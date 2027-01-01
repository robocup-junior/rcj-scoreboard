"""The dashboard to-dos of the inspection: robots still to inspect before their next match or
run, robots that failed or have open conditions while their team plays soon, and robots that
lack an inspection that is due on the day their team plays."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.dashboard.progress import rings
from core.models import ReminderRule, TodoDismissal, UserPreference, tournament_tz
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import Inspection, InspectionPoint
from inspection.sports import hooks_for
from inspection.tests.factories import (
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 6, 10, 8, 0, tzinfo=datetime.UTC)


def _context(league, now=NOW):
    return TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), now=now, leagues=[league]
    )


def _shown(league):
    return [item for item in league_todo(league, ctx=_context(league)) if not item.hidden]


def inspection_items(league, step="inspection_due"):
    return [item for item in _shown(league) if item.step == step]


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
    # They are counted here only, not as robots that play today without an inspection.
    assert inspection_items(league, "inspection_today") == []

    # A league that ignores a missing inspection asks for none.
    setup.on_missing = "ignore"
    setup.save()
    assert inspection_items(league) == []
    setup.on_missing = "block"
    setup.save()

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
    # They are the open conditions of a robot that plays soon.
    (item,) = inspection_items(league, "inspection_blocked")
    assert item.title == (
        "1 robot failed the inspection or has open conditions and plays within 4 hours"
    )


def test_the_todos_for_robots_that_play_soon_or_today(stage):
    """Slow on purpose: one league with a once and a daily point and one match serve the
    robots without an inspection today, the failed and the conditional robot, the hours of the
    setting, the ignore setting and the ring, each step starting from the state before."""
    league = stage.league
    setup = LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    daily = InspectionPointFactory(league=league, name="Each morning", moment="daily")
    start = NOW + datetime.timedelta(hours=2)
    match = MatchFactory(stage=stage, scheduled_start=start)
    home, away = (RobotFactory(team=team, number=1) for team in (match.home_team, match.away_team))

    def titles():
        found = {item.step: item for item in _shown(league)}
        return {
            step: found[step].title
            for step in ("inspection_due", "inspection_blocked", "inspection_today")
            if step in found
        }

    # Nothing inspected: both robots lack both inspections, and no other item counts them.
    (item,) = inspection_items(league, "inspection_today")
    assert titles() == {
        "inspection_today": "2 robots play today without the inspection that is due"
    }
    assert item.hint == "Due: Check-in, Each morning. Inspect them on the Inspections tab."
    assert (item.due, len(item.covers)) == (start, 4)

    # A team that plays tomorrow is not asked for today.
    match.scheduled_start = start + datetime.timedelta(days=1)
    match.save()
    assert titles() == {}
    match.scheduled_start = start
    match.save()

    # A robot that failed today's check plays soon; it is no longer one "without" a check.
    InspectionFactory(robot=home, inspection_date=NOW.date())
    InspectionFactory(
        robot=home, point=daily, inspection_date=NOW.date(), result=Inspection.Result.FAIL
    )
    (item,) = inspection_items(league, "inspection_blocked")
    assert titles() == {
        "inspection_blocked": (
            "1 robot failed the inspection or has open conditions and plays within 4 hours"
        ),
        "inspection_today": "1 robot plays today without the inspection that is due",
    }
    assert item.hint.startswith(f"{match.home_team.name} failed its inspection. ")
    assert item.due == start

    # The hours are the tournament's setting: the match is two hours away.
    rule = ReminderRule.objects.create(
        tournament=league.tournament, category="todo.inspection_blocked", reminders=[{"before": 60}]
    )
    assert "inspection_blocked" not in titles()
    rule.delete()

    # Open conditions block every point, so the other robot lacks no inspection any more.
    InspectionFactory(robot=away, inspection_date=NOW.date(), result=Inspection.Result.CONDITIONAL)
    (item,) = inspection_items(league, "inspection_blocked")
    assert titles() == {
        "inspection_blocked": (
            "2 robots failed the inspection or have open conditions and play within 4 hours"
        )
    }
    assert f"{match.away_team.name} has open conditions" in item.hint
    assert len(item.covers) == 2

    # The ring counts the rows the to-do list has judged: it reads no inspection again.
    ctx = _context(league)
    with CaptureQueriesContext(connection) as queries:
        found = rings(league.tournament, phase="live", staff=ctx.staff, todo_ctx=ctx)
    assert [(r.done, r.total) for r in found if r.label == "Inspection cleared"] == [(0, 2)]
    assert not [q["sql"] for q in queries if '"inspection_' in q["sql"]]

    # The status is in the key: open conditions that were dismissed do not hide a later fail.
    assert [cover.rsplit(":", 1)[1] for cover in item.covers] == ["failed", "conditional"]
    for cover in item.covers:
        TodoDismissal.objects.create(tournament=league.tournament, key=cover)
    assert inspection_items(league, "inspection_blocked")[0].dismissed
    InspectionFactory(
        robot=away, point=daily, inspection_date=NOW.date(), result=Inspection.Result.FAIL
    )
    assert not inspection_items(league, "inspection_blocked")[0].dismissed

    # A league that ignores a missing inspection asks for nothing.
    setup.on_missing = "ignore"
    setup.save()
    assert titles() == {}


def test_a_robot_that_plays_after_midnight_is_judged_on_the_day_of_the_match(stage):
    """The warning on the match's page judges on the match's day, and so does the to-do: a
    daily check failed today says nothing about a match tomorrow."""
    league = stage.league
    evening = datetime.datetime.combine(
        NOW.date(), datetime.time(23, 0), tzinfo=tournament_tz(league.tournament)
    )
    LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    daily = InspectionPointFactory(league=league, name="Each morning", moment="daily")
    match = MatchFactory(stage=stage, scheduled_start=evening + datetime.timedelta(hours=2))
    robot = RobotFactory(team=match.home_team, number=1)
    InspectionFactory(
        robot=robot, point=daily, inspection_date=evening.date(), result=Inspection.Result.FAIL
    )

    def blocked():
        found = league_todo(league, ctx=_context(league, now=evening))
        return [item for item in found if item.step == "inspection_blocked"]

    warnings = hooks_for("soccer").clearances([match]).values()
    (warning,) = [team for team in warnings if team.team == match.home_team]
    assert warning.robots[0].status == "missing"  # not inspected yet, on that day
    assert blocked() == []

    # A failed once check stands on the next day, so that robot is listed.
    other = RobotFactory(team=match.away_team, number=1)
    checkin = InspectionPoint.objects.get(league=league, moment="once")
    failed = InspectionFactory(
        robot=other, point=checkin, inspection_date=evening.date(), result=Inspection.Result.FAIL
    )
    (item,) = blocked()
    assert item.hint.startswith(f"{match.away_team.name} failed its inspection. ")
    failed.delete()

    match.scheduled_start = evening + datetime.timedelta(minutes=30)
    match.save()
    (item,) = blocked()
    assert item.hint.startswith(f"{match.home_team.name} failed its inspection. ")


def test_a_run_left_open_from_an_earlier_day_is_judged_on_today():
    yesterday = NOW - datetime.timedelta(days=1)
    league = LeagueFactory(league_type="rescue")
    first = RescueRunFactory(stage__league=league, start_time=yesterday)
    second = RescueRunFactory(stage=first.stage, start_time=yesterday)
    for run in (first, second):
        run.team = TeamFactory(league=league)
        run.save()
    LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    daily = InspectionPointFactory(league=league, name="Each morning", moment="daily")
    passed, failed = Inspection.Result.PASS, Inspection.Result.FAIL
    # The first robot was repaired since yesterday, the second broke since then.
    for run, results in ((first, (failed, passed)), (second, (passed, failed))):
        robot = RobotFactory(team=run.team, number=1)
        for moment, result in zip((yesterday, NOW), results, strict=True):
            InspectionFactory(
                robot=robot, point=daily, inspection_date=moment.date(), result=result
            )

    (item,) = inspection_items(league, "inspection_blocked")
    assert item.hint.startswith(f"{second.team.name} failed its inspection. ")
    assert len(item.covers) == 1
