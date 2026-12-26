"""The inspection app's own tables: occasions, photos, the site library and league setup."""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import TeamFactory
from inspection.models import (
    Inspection,
    Photo,
)
from inspection.tests.factories import (
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


def test_an_occasion_the_sport_does_not_know_cannot_be_recorded(league):
    LeagueInspectionFactory(league=league, mode="every_game")
    robot = RobotFactory(team=TeamFactory(league=league))
    inspection = Inspection(robot=robot, inspection_date="2026-01-01", result="pass")
    inspection.occasion = "match:1"
    with pytest.raises(ValidationError):
        inspection.clean()


def test_a_photo_is_of_a_robot_or_of_a_team_not_both(tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    robot = RobotFactory()
    assert PhotoFactory(robot=robot).robot == robot
    with pytest.raises(ValidationError):
        Photo(robot=robot, team=robot.team, photo_date="2026-01-01").check_owner()
    with pytest.raises(ValidationError):
        Photo(photo_date="2026-01-01").check_owner()
