import pytest

from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    ModuleFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


def test_factories_build_valid_objects():
    profile = LeagueInspectionProfileFactory()
    assert profile.pk and profile.robots_per_team >= 1

    robot = RobotFactory()
    assert robot.pk and robot.number >= 1

    module = ModuleFactory()
    assert module.pk and module.mac_address

    inspection = InspectionFactory()
    assert inspection.pk and inspection.result
