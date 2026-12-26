"""Inspection domain rules: criteria, statuses, model and form guards."""

import datetime

import pytest
from django.core.exceptions import ValidationError

from inspection.models import (
    Photo,
    photo_path,
)
from inspection.rules import day_clearances
from inspection.service import (
    team_inspection_statuses,
)
from inspection.tests.factories import (
    InspectionFactory,
    RobotFactory,
)

DAY = datetime.date(2026, 6, 10)


def team_inspection_status(team, date):
    profile = getattr(team.league, "inspection_setup", None)
    return team_inspection_statuses([(team.pk, date)], {team.pk: profile})[(team.pk, date)]


def team_inspection_robots(team, date):
    profile = getattr(team.league, "inspection_setup", None)
    robots = day_clearances([team], profile, date)[team.pk].robots if profile else []
    return [{"robot": r.number, "status": r.status, "note": r.note} for r in robots]


@pytest.mark.django_db
class TestModels:
    def test_photo_inspection_must_belong_to_same_robot(self):
        inspection = InspectionFactory()
        robot = inspection.robot
        assert Photo.objects.create(robot=robot, image="r/x.png", inspection=inspection).pk
        assert Photo.objects.create(robot=robot, image="r/y.png").inspection is None
        with pytest.raises(ValidationError) as exc:
            Photo.objects.create(robot=RobotFactory(), image="r/z.png", inspection=inspection)
        assert "inspection" in exc.value.message_dict
        team = robot.team
        path = photo_path(Photo(robot=robot), "front.jpg")
        assert path == f"robots/{team.league.tournament_id}/{team.pk}/front.jpg"
