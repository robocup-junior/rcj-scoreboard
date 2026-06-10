import pytest

from core.tests.factories import TeamFactory
from soccer.inspection import ensure_robots
from soccer.models import Robot
from soccer.tests.factories import LeagueInspectionProfileFactory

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
