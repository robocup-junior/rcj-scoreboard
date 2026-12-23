"""The inspection app's own tables: occasions, photos, the site library and league setup."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import TeamFactory
from inspection.models import (
    ChecklistTemplate,
    Inspection,
    InspectionPoint,
    LeagueInspection,
    Photo,
)
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
def test_a_plain_inspection_is_one_per_robot_and_day():
    inspection = InspectionFactory()
    with pytest.raises(IntegrityError), transaction.atomic():
        InspectionFactory(robot=inspection.robot, inspection_date=inspection.inspection_date)


@pytest.mark.sweep
def test_an_inspection_per_occasion_is_one_per_robot_and_occasion():
    robot = RobotFactory()
    first = InspectionFactory(robot=robot, occasion="match:1")
    # Another occasion on the same day, and the plain record of the day, are different records.
    InspectionFactory(robot=robot, occasion="match:2", inspection_date=first.inspection_date)
    InspectionFactory(robot=robot, inspection_date=first.inspection_date)
    with pytest.raises(IntegrityError), transaction.atomic():
        InspectionFactory(robot=robot, occasion="match:1")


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


@pytest.mark.sweep
def test_the_database_refuses_a_photo_of_nothing(tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    with pytest.raises(IntegrityError), transaction.atomic():
        Photo.objects.bulk_create([Photo(photo_date="2026-01-01", image="x.png")])


@pytest.mark.sweep
def test_the_site_library_has_no_tournament_and_its_names_are_unique_per_sport():
    ChecklistTemplate.objects.create(name="Line", sport="rescue")
    ChecklistTemplate.objects.create(name="Line", sport="soccer")
    with pytest.raises(IntegrityError), transaction.atomic():
        ChecklistTemplate.objects.create(name="Line", sport="rescue")


@pytest.mark.sweep
def test_a_league_setup_blocks_by_default_and_is_inspected_only_with_a_point(league):
    setup = LeagueInspectionFactory(league=league, mode=None)
    assert setup.on_missing == LeagueInspection.OnMissing.BLOCK
    assert setup.mode is None
    InspectionPointFactory(league=league, name="Entry", moment="before_each")
    assert LeagueInspection.objects.get(pk=setup.pk).mode == "every_game"


@pytest.mark.sweep
def test_a_tournament_with_points_and_recorded_inspections_can_be_deleted(host_client, tournament):
    from core.models import Tournament

    setup = LeagueInspectionFactory(league__tournament=tournament)
    point = setup.league.inspection_points.get()
    robot = RobotFactory(team__league=setup.league)
    InspectionFactory(robot=robot, point=point, checklist_version=point.checklist.current_version())

    response = host_client.post(f"/t/{tournament.slug}/delete/", {"confirm_slug": tournament.slug})

    assert response.status_code == 302 and response["Location"] == "/"
    assert not Tournament.objects.filter(pk=tournament.pk).exists()
    assert not Inspection.objects.exists() and not InspectionPoint.objects.exists()
    assert not ChecklistTemplate.objects.filter(tournament=tournament).exists()


@pytest.mark.sweep
def test_a_checklist_or_point_in_use_cannot_be_deleted_directly(league):
    from django.db.models import RestrictedError

    setup = LeagueInspectionFactory(league=league)
    point = setup.league.inspection_points.get()
    checklist = point.checklist
    with pytest.raises(RestrictedError):
        checklist.delete()

    InspectionFactory(point=point, checklist_version=checklist.current_version())
    with pytest.raises(RestrictedError):
        point.delete()
    point.checklist = ChecklistTemplateFactory(tournament=league.tournament)
    point.save()
    with pytest.raises(RestrictedError):
        checklist.delete()  # the recorded version still holds it


@pytest.mark.sweep
def test_an_inspection_cannot_be_saved_without_its_checklist_version():
    with pytest.raises(IntegrityError), transaction.atomic():
        InspectionFactory(checklist_version=None)
