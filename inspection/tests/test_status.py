"""The Inspections tab's rows and Due today."""

import datetime

import pytest

from core.models import tournament_tz
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from inspection import status
from inspection.models import Inspection, InspectionPoint
from inspection.tests.factories import (
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 6, 10, 8, 0, tzinfo=datetime.UTC)


def today(tournament):
    return NOW.astimezone(tournament_tz(tournament)).date()


def due_today(tournament, leagues):
    """The rows of ``leagues`` with a point due today, as the hub lists them."""
    return status.select(status.rows(tournament, list(leagues), now=NOW), due=True)


def names(rows):
    return [row.team.name for row in rows]


def _scenario_due_today_lists_once_never_passed_daily_not_done_and_next_occasion(tournament, stage):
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

    rows = due_today(tournament, [league])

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


def _scenario_before_each_is_due_only_when_the_next_occasion_is_today(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Tomorrow"),
        scheduled_start=NOW + datetime.timedelta(days=2),
    )
    assert names(due_today(tournament, [league])) == []


def _scenario_a_next_match_on_a_later_day_shows_its_day(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(days=2))
    row = next(
        row for row in status.rows(tournament, [league], now=NOW) if row.team == match.home_team
    )
    local = match.scheduled_start.astimezone(tournament_tz(tournament))
    assert row.next_occasion.label.endswith(f" on {local:%a} {local.day} {local:%b}")


# clause: IN-072
# clause: IN-100
def _scenario_a_before_each_row_not_passed_needs_and_links_the_form_for_its_next_match(
    tournament, stage
):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    pre = InspectionPoint.objects.get(league=league, moment="before_each")
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=2))
    key = f"match:{match.pk}"
    InspectionFactory(
        robot=RobotFactory(team=match.home_team, number=1),
        point=pre,
        inspection_date=today(tournament),
        occasion=key,
    )
    by_team = {row.team: row for row in status.rows(tournament, [league], now=NOW)}
    waiting, done = by_team[match.away_team], by_team[match.home_team]
    assert waiting.need == "needs an inspection before this match"
    assert waiting.robots[0].url.endswith("?robot=1&new=1&occasion=match%3A" + str(match.pk))
    assert done.need == "" and done.robots[0].url.endswith("?robot=1")


# clause: IN-100
def _scenario_open_conditions_for_the_next_match_are_no_missing_inspection(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    pre = InspectionPoint.objects.get(league=league, moment="before_each")
    match = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=2))
    InspectionFactory(
        robot=RobotFactory(team=match.home_team, number=1),
        point=pre,
        inspection_date=today(tournament),
        occasion=f"match:{match.pk}",
        result=Inspection.Result.CONDITIONAL,
    )
    rows = status.rows(tournament, [league], now=NOW)
    row = next(row for row in rows if row.team == match.home_team)
    assert row.status == "conditional" and row.need == ""
    assert row.robots[0].url.endswith("&new=1&occasion=match%3A" + str(match.pk))


def _scenario_a_played_match_asks_for_no_inspection(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    played = MatchFactory(stage=stage, scheduled_start=NOW - datetime.timedelta(days=1))
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=played.pk).update(status=Match.Status.COMPLETED)
    RobotFactory(team=played.home_team, number=1)
    yesterday = today(tournament) - datetime.timedelta(days=1)

    for rows in (
        status.rows(tournament, [league], day=yesterday, now=NOW),
        status.rows(tournament, [league], now=NOW, occasion_key=f"match:{played.pk}"),
    ):
        row = next(row for row in rows if row.team == played.home_team)
        assert row.next_occasion.key == f"match:{played.pk}" and row.status != "ok"
        assert row.need == "" and row.robots[0].url.endswith("?robot=1")


# clause: IN-101
def _scenario_a_chosen_match_keeps_its_teams_judged_for_it(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    pre = InspectionPoint.objects.get(league=league, moment="before_each")
    first = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(hours=1))
    later = MatchFactory(
        stage=stage,
        home_team=first.home_team,
        scheduled_start=NOW + datetime.timedelta(hours=4),
    )
    InspectionFactory(
        robot=RobotFactory(team=first.home_team, number=1),
        point=pre,
        inspection_date=today(tournament),
        occasion=f"match:{first.pk}",
    )
    TeamFactory(league=league, name="Idle")

    def statuses(key):
        rows = status.rows(tournament, [league], now=NOW, occasion_key=key)
        return {row.team.name: row.status for row in rows}

    assert statuses(f"match:{first.pk}") == {
        first.home_team.name: "ok",
        first.away_team.name: "missing",
    }
    assert statuses(f"match:{later.pk}") == {
        first.home_team.name: "missing",  # passed for the first match, not for this one
        later.away_team.name: "missing",
    }
    assert statuses("match:0") == {}


# clause: IN-101
def _scenario_a_chosen_match_on_another_day_is_judged_on_its_own_day(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    morning = InspectionPointFactory(league=league, name="Morning", moment="daily")
    tomorrow = MatchFactory(stage=stage, scheduled_start=NOW + datetime.timedelta(days=1))
    InspectionFactory(
        robot=RobotFactory(team=tomorrow.home_team, number=1),
        point=morning,
        inspection_date=today(tournament),
    )

    rows = status.rows(tournament, [league], now=NOW, occasion_key=f"match:{tomorrow.pk}")

    row = next(r for r in rows if r.team == tomorrow.home_team and r.point == morning)
    assert row.status == "missing"  # today's daily check does not count for tomorrow's match
    # and nothing an inspector records today makes it count, so Due today does not list it
    assert status.select(rows, due=True) == []


# clause: IN-101
def _scenario_due_today_for_a_chosen_earlier_match_lists_what_can_still_change(tournament, stage):
    league = stage.league
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=2)
    InspectionPointFactory(league=league, name="Arrival", moment="once")
    morning = InspectionPointFactory(league=league, name="Morning", moment="daily")
    left_over = MatchFactory(stage=stage, scheduled_start=NOW - datetime.timedelta(days=1))
    InspectionFactory(
        robot=RobotFactory(team=left_over.home_team, number=2),
        point=morning,
        inspection_date=today(tournament) - datetime.timedelta(days=1),
        result=Inspection.Result.CONDITIONAL,
    )

    rows = status.rows(tournament, [league], now=NOW, occasion_key=f"match:{left_over.pk}")

    due = {(row.team, row.point.name) for row in status.select(rows, due=True)}
    home, away = left_over.home_team, left_over.away_team
    # Robot 2's open Conditional can still be met or cleared today at every point, though
    # robot 1 has no record. A once or daily check made today does not count for yesterday's
    # match, so the away team's missing ones are not due; the match's own record still counts.
    assert due == {
        (home, "Arrival"),
        (home, "Morning"),
        (home, "Before each match"),
        (away, "Before each match"),
    }
    morning_row = next(r for r in rows if r.team == home and r.point.name == "Morning")
    assert morning_row.status == "missing"
    # Its Inspect button goes to the robot with the open Conditional, not the missing one.
    assert morning_row.inspect_url == morning_row.robots[1].url != morning_row.robots[0].url


def _scenario_an_open_conditional_is_due_and_a_cleared_one_is_not(tournament, stage):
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
    rows = due_today(tournament, [league])
    assert names(rows) == ["Open"]
    assert rows[0].status == "conditional"


def _scenario_due_today_sorted_by_next_occasion_then_team(tournament, stage):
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
    rows = due_today(tournament, [league])
    ordered = [n for n in names(rows) if n in {"Alpha", "Bravo", "Charlie", "Aardvark"}]
    assert ordered == ["Bravo", "Charlie", "Alpha", "Aardvark"]
    assert none.name in names(rows)


def _scenario_league_without_points_not_listed(tournament, stage):
    LeagueInspectionFactory(league=stage.league, mode=None)
    TeamFactory(league=stage.league)
    other = LeagueFactory(tournament=tournament, abbrev="NP", name="No points")
    TeamFactory(league=other)
    assert due_today(tournament, [stage.league, other]) == []
    assert status.rows(tournament, [stage.league, other], now=NOW) == []


def _scenario_rescue_has_no_next_occasion_but_daily_still_works(tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueInspectionFactory(league=rescue, mode="daily", robots_per_team=1)
    team = TeamFactory(league=rescue, name="Robo")
    rows = due_today(tournament, [rescue])
    assert names(rows) == ["Robo"]
    assert rows[0].next_occasion is None and rows[0].single_robot
    InspectionFactory(
        robot=RobotFactory(team=team, number=1),
        point=InspectionPoint.objects.get(league=rescue),
        inspection_date=today(tournament),
    )
    assert due_today(tournament, [rescue]) == []


def _fresh_stage(tournament):
    return StageFactory(league=LeagueFactory(tournament=tournament))


@pytest.mark.sweep
def test_due_today_lists_what_can_still_change(tournament):
    """Slow on purpose: each scenario takes a league of its own in one tournament, so the
    world is built once."""
    for scenario in (
        _scenario_due_today_lists_once_never_passed_daily_not_done_and_next_occasion,
        _scenario_before_each_is_due_only_when_the_next_occasion_is_today,
        _scenario_an_open_conditional_is_due_and_a_cleared_one_is_not,
        _scenario_due_today_sorted_by_next_occasion_then_team,
        _scenario_due_today_for_a_chosen_earlier_match_lists_what_can_still_change,
    ):
        scenario(tournament, _fresh_stage(tournament))
    _scenario_league_without_points_not_listed(tournament, _fresh_stage(tournament))
    _scenario_rescue_has_no_next_occasion_but_daily_still_works(tournament)


def test_rows_judge_a_team_for_its_next_or_chosen_match(tournament):
    """Slow on purpose: each scenario takes a league of its own in one tournament."""
    for scenario in (
        _scenario_a_next_match_on_a_later_day_shows_its_day,
        _scenario_a_before_each_row_not_passed_needs_and_links_the_form_for_its_next_match,
        _scenario_open_conditions_for_the_next_match_are_no_missing_inspection,
        _scenario_a_played_match_asks_for_no_inspection,
        _scenario_a_chosen_match_keeps_its_teams_judged_for_it,
        _scenario_a_chosen_match_on_another_day_is_judged_on_its_own_day,
    ):
        scenario(tournament, _fresh_stage(tournament))
