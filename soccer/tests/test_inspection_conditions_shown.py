"""W3-C4 (IN-08): who met a condition, from where and at which match; who cleared it."""

import datetime

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory, UserFactory
from inspection.models import Inspection, InspectionCondition
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import match_occasion
from soccer.tests.factories import MatchFactory
from soccer.tests.test_inspection_views import html, robot_url

pytestmark = pytest.mark.django_db


def _world(league):
    LeagueInspectionFactory(league=league, mode="daily", robots_per_team=1)
    team = TeamFactory(league=league)
    robot = RobotFactory(team=team, number=1)
    return team, robot


def test_a_met_condition_names_who_how_and_which_match(host_client, league, stage):
    team, robot = _world(league)
    match = MatchFactory(stage=stage, home_team=team, away_team=TeamFactory(league=league))
    user = UserFactory(first_name="Ada", last_name="Ref")
    inspection = InspectionFactory(robot=robot, result="conditional")
    InspectionCondition.objects.create(
        inspection=inspection,
        text="Tape",
        met_at=timezone.now(),
        met_by=user,
        met_via="app",
        met_occasion=match_occasion(match),
    )
    InspectionCondition.objects.create(inspection=inspection, text="Fix", position=1)
    page = html(host_client.get(robot_url(team)))
    assert f"met by Ada Ref via app at match {match.label}" in page
    assert ">open<" in page


def test_a_cleared_conditional_says_by_whom(host_client, league):
    team, robot = _world(league)
    user = UserFactory(first_name="Cora", last_name="Committee")
    day = datetime.date.today() - datetime.timedelta(days=1)
    inspection = InspectionFactory(
        robot=robot,
        result="conditional",
        inspection_date=day,
        cleared_at=timezone.now(),
        cleared_by=user,
        cleared_how="committee",
    )
    InspectionCondition.objects.create(inspection=inspection, text="Tape")
    page = html(host_client.get(robot_url(team), {"date": day.isoformat()}))
    assert "cleared by Cora Committee" in page
    assert Inspection.objects.count() == 1
