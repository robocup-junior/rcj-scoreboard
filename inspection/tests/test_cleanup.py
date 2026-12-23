"""Deleting a tournament removes its photo files; team photos reach the activity log."""

import os
import pathlib

import pytest
from auditlog.models import LogEntry
from django.core.files.base import ContentFile

from core.tests.factories import TeamFactory, TournamentFactory
from inspection.models import Photo
from inspection.tests.factories import PhotoFactory, RobotFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


def test_deleting_tournament_removes_photo_files(media_root, django_capture_on_commit_callbacks):
    tournament = TournamentFactory()
    robot = RobotFactory(team__league__tournament=tournament)
    robot_photo = PhotoFactory(robot=robot)
    team_photo = PhotoFactory(robot=None, team=TeamFactory(league=robot.team.league))
    other = PhotoFactory()  # another tournament: untouched
    for photo in (robot_photo, team_photo):
        # Read it through pathlib: ``photo.image.file`` would leave the stored file open.
        photo.thumbnail.save("t.png", ContentFile(pathlib.Path(photo.image.path).read_bytes()))
    files = [
        p for photo in (robot_photo, team_photo) for p in (photo.image.path, photo.thumbnail.path)
    ]
    assert all(os.path.exists(f) for f in files)

    with django_capture_on_commit_callbacks(execute=True):
        tournament.delete()

    assert not any(os.path.exists(f) for f in files)
    assert Photo.objects.get().pk == other.pk
    assert os.path.exists(other.image.path)


@pytest.mark.sweep
def test_team_photo_upload_and_delete_are_in_the_activity_log():
    team = TeamFactory()
    photo = PhotoFactory(robot=None, team=team)
    tournament_id = team.league.tournament_id
    photo.delete()
    entries = LogEntry.objects.filter(
        content_type__model="photo", additional_data__tournament_id=tournament_id
    )
    assert sorted(e.action for e in entries) == [LogEntry.Action.CREATE, LogEntry.Action.DELETE]
    assert all(e.additional_data["involves"]["team_ids"] == [team.pk] for e in entries)
