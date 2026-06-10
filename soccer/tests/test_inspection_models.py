import pytest

from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import LeagueInspectionProfile, Robot

pytestmark = pytest.mark.django_db


def test_profile_defaults_to_two_robots():
    league = LeagueFactory()
    profile = LeagueInspectionProfile.objects.create(
        league=league,
        category=LeagueInspectionProfile.Category.INFRARED,
    )
    assert profile.robots_per_team == 2


def test_profile_is_one_to_one_with_league():
    league = LeagueFactory()
    LeagueInspectionProfile.objects.create(
        league=league,
        category=LeagueInspectionProfile.Category.VISION,
    )
    with pytest.raises(Exception):  # noqa: B017
        LeagueInspectionProfile.objects.create(
            league=league,
            category=LeagueInspectionProfile.Category.INFRARED,
        )


def test_robot_number_unique_per_team():
    team = TeamFactory()
    Robot.objects.create(team=team, number=1)
    with pytest.raises(Exception):  # noqa: B017
        Robot.objects.create(team=team, number=1)


def test_same_number_allowed_across_teams():
    team_a = TeamFactory()
    team_b = TeamFactory()
    Robot.objects.create(team=team_a, number=1)
    Robot.objects.create(team=team_b, number=1)  # must not raise
    assert Robot.objects.filter(number=1).count() == 2
