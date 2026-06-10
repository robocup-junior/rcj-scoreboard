import datetime

import pytest

from core.tests.factories import TeamFactory, TournamentFactory
from soccer.inspection import (
    ensure_robots,
    suggest_result,
    team_inspection_status,
    tournament_today,
)
from soccer.models import Inspection, Robot
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


def test_ensure_robots_creates_count_from_profile():
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    team = TeamFactory(league=profile.league)
    robots = ensure_robots(team)
    assert [r.number for r in robots] == [1, 2]


def test_ensure_robots_is_idempotent():
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    team = TeamFactory(league=profile.league)
    ensure_robots(team)
    ensure_robots(team)
    assert Robot.objects.filter(team=team).count() == 2


def test_ensure_robots_no_profile_returns_empty():
    team = TeamFactory()  # league has no profile
    assert list(ensure_robots(team)) == []


def test_lowering_count_never_deletes():
    profile = LeagueInspectionProfileFactory(robots_per_team=3)
    team = TeamFactory(league=profile.league)
    ensure_robots(team)
    assert Robot.objects.filter(team=team).count() == 3
    profile.robots_per_team = 1
    profile.save()
    ensure_robots(team)  # must not delete robots 2 and 3
    assert Robot.objects.filter(team=team).count() == 3


def test_tournament_today_uses_tournament_tz():
    # Kiribati (UTC+14) vs Honolulu (UTC-10): pick a UTC instant where the
    # local date differs across the two zones, then assert per-zone date.
    fixed = datetime.datetime(2026, 6, 10, 23, 0, tzinfo=datetime.UTC)
    t_east = TournamentFactory(timezone="Pacific/Kiritimati")  # UTC+14 -> 11 Jun
    t_west = TournamentFactory(timezone="Pacific/Honolulu")  # UTC-10 -> 10 Jun

    class _Fixed:
        @staticmethod
        def now():
            return fixed

    # Patch timezone.now used inside the helper.
    import soccer.inspection as mod

    orig = mod.timezone.now
    mod.timezone.now = _Fixed.now
    try:
        assert tournament_today(t_east) == datetime.date(2026, 6, 11)
        assert tournament_today(t_west) == datetime.date(2026, 6, 10)
    finally:
        mod.timezone.now = orig


def test_tournament_today_invalid_tz_falls_back_to_utc():
    t = TournamentFactory(timezone="Not/AZone")
    # Should not raise; returns a date.
    assert isinstance(tournament_today(t), datetime.date)


def test_suggest_result_all_pass():
    assert suggest_result([True, True, True]) == Inspection.Result.PASS


def test_suggest_result_any_fail():
    assert suggest_result([True, False, True]) == Inspection.Result.FAIL


def test_suggest_result_unknown_values_ignored_for_pass():
    # None = not yet measured; treated as not-failing for the suggestion.
    assert suggest_result([True, None, True]) == Inspection.Result.PASS


def test_status_missing_when_no_robots():
    team = TeamFactory()
    assert team_inspection_status(team, datetime.date(2026, 6, 10)) == "missing"


def test_status_missing_when_a_robot_has_no_record():
    team = TeamFactory()
    RobotFactory(team=team, number=1)
    RobotFactory(team=team, number=2)
    day = datetime.date(2026, 6, 10)
    InspectionFactory(
        robot=team.robots.get(number=1), inspection_date=day, result=Inspection.Result.PASS
    )
    assert team_inspection_status(team, day) == "missing"


def test_status_failed_when_any_robot_failed():
    team = TeamFactory()
    r1 = RobotFactory(team=team, number=1)
    r2 = RobotFactory(team=team, number=2)
    day = datetime.date(2026, 6, 10)
    InspectionFactory(robot=r1, inspection_date=day, result=Inspection.Result.PASS)
    InspectionFactory(robot=r2, inspection_date=day, result=Inspection.Result.FAIL)
    assert team_inspection_status(team, day) == "failed"


def test_status_ok_when_pass_or_conditional():
    team = TeamFactory()
    r1 = RobotFactory(team=team, number=1)
    r2 = RobotFactory(team=team, number=2)
    day = datetime.date(2026, 6, 10)
    InspectionFactory(robot=r1, inspection_date=day, result=Inspection.Result.PASS)
    InspectionFactory(robot=r2, inspection_date=day, result=Inspection.Result.CONDITIONAL)
    assert team_inspection_status(team, day) == "ok"
