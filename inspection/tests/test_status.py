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


def _fresh_stage(tournament):
    return StageFactory(league=LeagueFactory(tournament=tournament))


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
