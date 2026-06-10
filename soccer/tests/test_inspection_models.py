import datetime

import pytest
from auditlog.registry import auditlog as _auditlog
from django.db import IntegrityError

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.models import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Module,
    Robot,
    RobotPhoto,
    robot_photo_path,
)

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
    with pytest.raises(IntegrityError):
        LeagueInspectionProfile.objects.create(
            league=league,
            category=LeagueInspectionProfile.Category.INFRARED,
        )


def test_robot_number_unique_per_team():
    team = TeamFactory()
    Robot.objects.create(team=team, number=1)
    with pytest.raises(IntegrityError):
        Robot.objects.create(team=team, number=1)


def test_same_number_allowed_across_teams():
    team_a = TeamFactory()
    team_b = TeamFactory()
    Robot.objects.create(team=team_a, number=1)
    Robot.objects.create(team=team_b, number=1)  # must not raise
    assert Robot.objects.filter(number=1).count() == 2


def test_module_mac_normalized_on_save():
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="a1b2c3d4e5f6")
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"


def test_module_mac_unique_per_tournament():
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    with pytest.raises(IntegrityError):
        # Same MAC, different input casing/format, same tournament.
        Module.objects.create(tournament=tournament, mac_address="a1-b2-c3-d4-e5-f6")


def test_module_save_rejects_malformed_mac():
    from django.core.exceptions import ValidationError

    tournament = TournamentFactory()
    with pytest.raises(ValidationError):
        Module.objects.create(tournament=tournament, mac_address="not-a-mac")


def test_same_mac_allowed_across_tournaments():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    Module.objects.create(tournament=t1, mac_address="A1:B2:C3:D4:E5:F6")
    Module.objects.create(tournament=t2, mac_address="A1:B2:C3:D4:E5:F6")  # no raise
    assert Module.objects.count() == 2


def _robot():
    return Robot.objects.create(team=TeamFactory(), number=1)


def test_one_inspection_per_robot_per_day():
    robot = _robot()
    day = datetime.date(2026, 6, 10)
    Inspection.objects.create(robot=robot, inspection_date=day, result=Inspection.Result.PASS)
    with pytest.raises(IntegrityError):
        Inspection.objects.create(robot=robot, inspection_date=day, result=Inspection.Result.FAIL)


def test_measurement_unique_per_criterion():
    robot = _robot()
    insp = Inspection.objects.create(
        robot=robot, inspection_date=datetime.date(2026, 6, 10), result=Inspection.Result.PASS
    )
    InspectionMeasurement.objects.create(
        inspection=insp, criterion_key="diameter_cm", value_number=17
    )
    with pytest.raises(IntegrityError):
        InspectionMeasurement.objects.create(
            inspection=insp, criterion_key="diameter_cm", value_number=18
        )


def test_ok_results_constant():
    assert Inspection.Result.PASS in Inspection.OK_RESULTS
    assert Inspection.Result.CONDITIONAL in Inspection.OK_RESULTS
    assert Inspection.Result.FAIL not in Inspection.OK_RESULTS


def test_robot_photo_path_groups_by_tournament_and_team():
    robot = _robot()
    photo = RobotPhoto(robot=robot)
    path = robot_photo_path(photo, "front.jpg")
    tournament_id = robot.team.league.tournament_id
    assert path == f"robots/{tournament_id}/{robot.team.pk}/front.jpg"


def test_inspection_models_are_audited():
    registered = _auditlog.get_models()
    assert LeagueInspectionProfile in registered
    assert Robot in registered
    assert Module in registered
    assert Inspection in registered
    assert InspectionMeasurement in registered
    assert RobotPhoto in registered


def test_robots_per_team_is_capped():
    from django.core.exceptions import ValidationError as DjangoValidationError

    from soccer.tests.factories import LeagueInspectionProfileFactory

    profile = LeagueInspectionProfileFactory.build(robots_per_team=5000)
    with pytest.raises(DjangoValidationError) as exc:
        profile.full_clean(exclude=["league"])
    assert "robots_per_team" in exc.value.message_dict


def test_robot_number_zero_is_rejected():
    from django.db import IntegrityError, transaction

    from core.tests.factories import TeamFactory
    from soccer.models import Robot

    team = TeamFactory()
    with pytest.raises(IntegrityError), transaction.atomic():
        Robot.objects.create(team=team, number=0)


def test_photo_accepts_same_robot_inspection():
    from soccer.tests.factories import InspectionFactory

    inspection = InspectionFactory()
    photo = RobotPhoto.objects.create(
        robot=inspection.robot, image="robots/x.png", inspection=inspection
    )
    assert photo.pk is not None


def test_photo_accepts_no_inspection():
    from soccer.tests.factories import RobotFactory

    photo = RobotPhoto.objects.create(robot=RobotFactory(), image="robots/x.png")
    assert photo.inspection is None


def test_photo_rejects_other_robots_inspection():
    from django.core.exceptions import ValidationError as DjangoValidationError

    from soccer.tests.factories import InspectionFactory, RobotFactory

    inspection = InspectionFactory()
    other_robot = RobotFactory()
    with pytest.raises(DjangoValidationError) as exc:
        RobotPhoto.objects.create(robot=other_robot, image="robots/x.png", inspection=inspection)
    assert "inspection" in exc.value.message_dict
