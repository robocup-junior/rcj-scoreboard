import pytest

from core.tests.factories import LeagueFactory
from soccer.models import LeagueInspectionProfile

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
