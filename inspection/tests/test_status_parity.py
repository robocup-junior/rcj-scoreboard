"""The hub's per-point status and the gate's clearance are one rule: they must agree.

``status.point_status`` is what the Inspections tab shows for a robot and a point;
``inspection.rules`` is what lets the robot onto the field. Same inputs (once / daily / before
each, a pass, fail or open conditional, today or before, an occasion earlier or later than the
asked one) must give the same answer ("pregame", the gate's word for a missing record for the
occasion, is "missing" on the hub).
"""

import datetime

import pytest

from core.models import tournament_tz
from core.tests.factories import TeamFactory
from inspection import status
from inspection.rules import day_clearances
from inspection.tests.factories import (
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

NOW = datetime.datetime(2026, 6, 10, 8, 0, tzinfo=datetime.UTC)
DAY = datetime.timedelta(days=1)

PASS, FAIL, COND = "pass", "fail", "conditional"
# A record: (result, "today" | "before", occasion: None | "A" | "B")
DAY_CASES = {
    "nothing": [],
    "pass today": [(PASS, "today", None)],
    "pass before": [(PASS, "before", None)],
    "fail today": [(FAIL, "today", None)],
    "fail before": [(FAIL, "before", None)],
    "cond today": [(COND, "today", None)],
    "cond before": [(COND, "before", None)],
    "fail then pass today": [(FAIL, "before", None), (PASS, "today", None)],
    "pass then fail today": [(PASS, "before", None), (FAIL, "today", None)],
    "cond then pass today": [(COND, "before", None), (PASS, "today", None)],
    "pass before then cond today": [(PASS, "before", None), (COND, "today", None)],
}
OCCASION_CASES = {
    "nothing": [],
    "pass for it": [(PASS, "today", "A")],
    "fail for it": [(FAIL, "today", "A")],
    "cond for it": [(COND, "today", "A")],
    "pass for a later one": [(PASS, "today", "B")],
    "fail for a later one": [(FAIL, "today", "B")],
    "cond for a later one": [(COND, "today", "B")],
    "pass for it, cond for a later one": [(PASS, "today", "A"), (COND, "today", "B")],
    "pass for a later one, cond for it": [(PASS, "today", "B"), (COND, "today", "A")],
    "pass earlier": [(PASS, "before", None)],
    "cond earlier": [(COND, "before", None)],
    # An older open Conditional and a newer record for the asked occasion, in both orders of
    # recording (the date, not the order of saving, decides which is newer).
    "older cond, then pass for it": [(COND, "before", None), (PASS, "today", "A")],
    "pass for it, then older cond": [(PASS, "today", "A"), (COND, "before", None)],
    "older cond, then fail for it": [(COND, "before", None), (FAIL, "today", "A")],
    "fail for it, then older cond": [(FAIL, "today", "A"), (COND, "before", None)],
    "older cond, then cond for it": [(COND, "before", None), (COND, "today", "A")],
    "cond for it, then older cond": [(COND, "today", "A"), (COND, "before", None)],
}


def _league(stage, mode):
    league = stage.league
    LeagueInspectionFactory(league=league, mode=mode, robots_per_team=1)
    return league


def _new_team(league):
    team = TeamFactory(league=league)
    return team, RobotFactory(team=team, number=1)


def _record(robot, spec, day, matches):
    result, when, occasion = spec
    return InspectionFactory(
        robot=robot,
        result=result,
        inspection_date=day if when == "today" else day - DAY,
        occasion=f"match:{matches[occasion].pk}" if occasion else "",
    )


def _hub(tournament, league, team, **kwargs):
    row = next(r for r in status.rows(tournament, [league], now=NOW, **kwargs) if r.team == team)
    return row.status


def _gate(clearance):
    state = clearance.robots[0].status
    return "missing" if state == "pregame" else state


# The cases are many and cheap, so each test builds one league and gives every case its own
# team. The default run takes a representative few per mode (a pass, a fail and an open
# conditional, today and before, and records made in both orders); the sweep takes them all.
DEFAULT_DAY = {
    "once": ["nothing", "pass before", "fail today", "cond then pass today"],
    "daily": [
        "nothing",
        "pass today",
        "pass before",
        "fail then pass today",
        "pass before then cond today",
    ],
}
DEFAULT_OCCASION = {
    False: ["nothing", "pass for a later one, cond for it", "older cond, then pass for it"],
    True: ["pass for it", "fail for a later one", "cond for it, then older cond"],
}


def _check_day(tournament, stage, mode, names):
    league = _league(stage, mode)
    day = NOW.astimezone(tournament_tz(tournament)).date()
    for name in names:
        team, robot = _new_team(league)
        for spec in DAY_CASES[name]:
            _record(robot, spec, day, {})
        gate = day_clearances([team], league.inspection_setup, day)[team.pk]
        assert _hub(tournament, league, team) == _gate(gate), name


def _check_before_each(tournament, stage, first_played, names):
    league = _league(stage, "every_game")
    day = NOW.astimezone(tournament_tz(tournament)).date()
    for name in names:
        team, robot = _new_team(league)
        a = MatchFactory(
            stage=stage, home_team=team, scheduled_start=NOW + datetime.timedelta(hours=1)
        )
        b = MatchFactory(
            stage=stage, home_team=team, scheduled_start=NOW + datetime.timedelta(hours=3)
        )
        if first_played:
            a.status = Match.Status.CANCELLED
            a.save()
        asked, other = (b, a) if first_played else (a, b)
        # "A" is always the asked occasion, "B" the other one
        matches = {"A": asked, "B": other}
        for spec in OCCASION_CASES[name]:
            _record(robot, spec, day, matches)
        gate = KIND.clearances([asked], today=day)[(asked.pk, "home")]
        assert _hub(tournament, league, team) == _gate(gate), name


@pytest.mark.sweep
@pytest.mark.parametrize("mode", ["once", "daily"])
def test_once_and_daily_agree(tournament, stage, mode):
    _check_day(tournament, stage, mode, DEFAULT_DAY[mode])


@pytest.mark.sweep
@pytest.mark.parametrize("mode", ["once", "daily"])
def test_once_and_daily_agree_in_every_case(tournament, stage, mode):
    _check_day(tournament, stage, mode, DAY_CASES)


@pytest.mark.sweep
@pytest.mark.parametrize("first_played", [False, True], ids=["asked: first", "asked: second"])
def test_before_each_agrees_with_the_gate(tournament, stage, first_played):
    _check_before_each(tournament, stage, first_played, DEFAULT_OCCASION[first_played])


@pytest.mark.sweep
@pytest.mark.parametrize("first_played", [False, True], ids=["asked: first", "asked: second"])
def test_before_each_agrees_with_the_gate_in_every_case(tournament, stage, first_played):
    _check_before_each(tournament, stage, first_played, OCCASION_CASES)


@pytest.mark.sweep
def test_a_chosen_match_left_from_yesterday_and_inspected_today_agrees(tournament, stage):
    """The hub judges a chosen match on its own day, and counts its own record made later, as
    the gate does (a match left over from yesterday, inspected today); that record also replaces
    an open conditional at every point."""
    league = _league(stage, "every_game")
    day = NOW.astimezone(tournament_tz(tournament)).date()
    for name in ["pass for it", "cond for it", "older cond, then pass for it"]:
        team, robot = _new_team(league)
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=NOW - DAY)
        for spec in OCCASION_CASES[name]:
            _record(robot, spec, day, {"A": match})
        gate = KIND.clearances([match], today=day)[(match.pk, "home")]
        key = f"match:{match.pk}"
        assert _hub(tournament, league, team, occasion_key=key) == _gate(gate), name


def test_a_chosen_match_record_made_later_replaces_an_open_conditional_at_every_point(
    tournament, stage
):
    league = _league(stage, "every_game")
    day = NOW.astimezone(tournament_tz(tournament)).date()
    morning = InspectionPointFactory(league=league, name="Morning", moment="daily")
    team, robot = _new_team(league)
    match = MatchFactory(stage=stage, home_team=team, scheduled_start=NOW - DAY)
    InspectionFactory(robot=robot, point=morning, inspection_date=day - DAY, result=COND)
    _record(robot, (PASS, "today", "A"), day, {"A": match})
    gate = KIND.clearances([match], today=day)[(match.pk, "home")]
    rows = status.rows(tournament, [league], now=NOW, occasion_key=f"match:{match.pk}")
    assert _gate(gate) == "ok"
    assert {r.point.name: r.status for r in rows if r.team == team}[morning.name] == "ok"
