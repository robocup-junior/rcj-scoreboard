"""Robot photos: upload normalisation, authorised serving, and storage cleanup."""

import hashlib
import io
import os
import pathlib

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from inspection.forms import PhotoForm
from inspection.models import ChecklistTemplate, Photo
from inspection.nav import team_url
from inspection.photos import ROBOT_PHOTO_THUMB_EDGE
from inspection.service import tournament_today
from inspection.tests.factories import LeagueInspectionFactory, PhotoFactory, RobotFactory
from inspection.tests.test_photos import _gps_jpeg, _pixels_equal, _png, _upload

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def team(league):
    LeagueInspectionFactory(league=league, robots_per_team=1)
    checklist = ChecklistTemplate.objects.get(tournament=league.tournament)
    checklist.team_photo = True
    checklist.save()
    return TeamFactory(league=league)


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


def _url(team, name, **extra):
    kwargs = {"slug": team.league.tournament.slug, "team_pk": team.pk}
    return reverse(f"inspection:{name}", kwargs={**kwargs, **extra})


def _post(client, team, upload=None, robot=1, follow=False, **extra):
    """Add a photo of robot ``robot``; ``robot=None`` adds a team photo."""
    data = {"image": upload or _png(), **extra}
    if robot:
        data["robot"] = robot
    return client.post(_url(team, "photo_upload"), data, follow=follow)


def _page(team, robot=1, **query):
    return team_url(team.league.tournament.slug, team, robot, **query)


class TestUploadAndServe:
    def test_stored_original_has_no_gps_and_the_same_pixels(self, inspector_client, team):
        raw = _gps_jpeg(orientation=6)
        upload = SimpleUploadedFile("gps.jpg", raw, content_type="image/jpeg")
        assert _post(inspector_client, team, upload).status_code == 302
        photo = Photo.objects.get()
        stored = pathlib.Path(photo.image.path).read_bytes()
        assert b"SecretCam" not in stored
        with Image.open(io.BytesIO(stored)) as im:
            assert not im.getexif().get_ifd(0x8825)
        assert _pixels_equal(raw, stored)
        with photo.thumbnail.open("rb") as f, Image.open(f) as thumb:
            assert thumb.size == (48, 64)  # orientation 6 applied to the thumbnail

    def test_original_is_stored_unchanged_with_a_thumbnail(self, inspector_client, team):
        upload = _upload(Image.new("RGB", (1600, 900), "red"), "front.jpg", "JPEG", quality=92)
        digest = hashlib.sha256(upload.read()).hexdigest()
        upload.seek(0)
        resp = _post(inspector_client, team, upload)
        assert resp.status_code == 302
        assert resp["Location"] == _page(team)
        photo = Photo.objects.get(robot=team.robots.get(number=1))
        assert photo.team is None
        assert photo.photo_date == tournament_today(team.league.tournament)
        with photo.image.open("rb") as stored:
            assert hashlib.sha256(stored.read()).hexdigest() == digest
        with photo.thumbnail.open("rb") as thumb_file, Image.open(thumb_file) as thumb:
            assert max(thumb.size) <= ROBOT_PHOTO_THUMB_EDGE
        assert "thumbs/" in photo.thumbnail.name

    def test_message_says_robot_or_team_photo_saved(self, inspector_client, team):
        page = _post(inspector_client, team, follow=True).content.decode()
        assert "Robot photo saved." in page
        page = _post(inspector_client, team, robot=None, follow=True).content.decode()
        assert "Team photo saved." in page

    def test_team_photo_belongs_to_the_team_not_a_robot(self, inspector_client, team):
        assert _post(inspector_client, team, robot=None).status_code == 302
        photo = Photo.objects.get()
        assert photo.team == team and photo.robot is None
        assert not team.robots.exists()

    def test_reduced_copy_is_mentioned(self, inspector_client, team):
        resp = _post(inspector_client, team, reduced="1", follow=True)
        assert "a reduced copy: the original was over 20 MB" in resp.content.decode()

    def test_fetch_upload_answers_json(self, inspector_client, team):
        resp = inspector_client.post(
            _url(team, "photo_upload"),
            {"image": _png(), "robot": 1},
            headers={"X-Requested-With": "fetch"},
        )
        photo = Photo.objects.get()
        body = resp.json()
        assert resp.status_code == 200 and body["ok"] is True and body["id"] == photo.pk
        assert body["url"] == _url(team, "photo_image", photo_pk=photo.pk)
        assert body["thumb"] == body["url"] + "?variant=thumb"
        bad = inspector_client.post(
            _url(team, "photo_upload"),
            {"image": SimpleUploadedFile("a.jpg", b"nope", "image/jpeg"), "robot": 1},
            headers={"X-Requested-With": "fetch"},
        )
        assert bad.status_code == 400 and bad.json()["ok"] is False
        assert Photo.objects.count() == 1

    def test_uploads_add_and_never_replace(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            _post(inspector_client, team)
            _post(inspector_client, team)
            _post(inspector_client, team, robot=None)
            _post(inspector_client, team, robot=None)
        assert Photo.objects.filter(robot__isnull=False).count() == 2
        assert Photo.objects.filter(team=team).count() == 2
        assert all(pathlib.Path(p.image.path).exists() for p in Photo.objects.all())

    def test_page_shows_the_newest_thumbnail_and_older_ones_behind_it(self, inspector_client, team):
        _post(inspector_client, team)
        _post(inspector_client, team)
        _post(inspector_client, team, robot=None)
        page = inspector_client.get(_page(team)).content.decode()
        older, newest = Photo.objects.filter(robot__isnull=False).order_by("pk")
        assert _url(team, "photo_image", photo_pk=newest.pk) + "?variant=thumb" in page
        assert page.index("data-photo-newest") < page.index("data-photo-older-box")
        assert _url(team, "photo_image", photo_pk=older.pk) + "?variant=thumb" in page
        assert newest.image.url not in page and older.image.url not in page
        team_photo = Photo.objects.get(team=team)
        assert _url(team, "photo_image", photo_pk=team_photo.pk) + "?variant=thumb" in page

    def test_thumb_variant_serves_thumbnail_and_falls_back_to_original(
        self, inspector_client, team
    ):
        big = _upload(Image.new("RGB", (1600, 900), "red"), "x.jpg", "JPEG")
        _post(inspector_client, team, big)
        photo = Photo.objects.get()
        full = inspector_client.get(_url(team, "photo_image", photo_pk=photo.pk))
        thumb = inspector_client.get(
            _url(team, "photo_image", photo_pk=photo.pk), {"variant": "thumb"}
        )
        with Image.open(io.BytesIO(b"".join(full.streaming_content))) as image:
            assert image.size == (1600, 900)
        with Image.open(io.BytesIO(b"".join(thumb.streaming_content))) as image:
            assert max(image.size) <= ROBOT_PHOTO_THUMB_EDGE
        legacy = PhotoFactory(robot=photo.robot)
        served = inspector_client.get(
            _url(team, "photo_image", photo_pk=legacy.pk), {"variant": "thumb"}
        )
        with Image.open(io.BytesIO(b"".join(served.streaming_content))) as image:
            assert image.size == (10, 10)

    def test_a_photo_of_another_team_is_a_404(self, inspector_client, team):
        other = TeamFactory(league=team.league)
        robot_photo = PhotoFactory(robot=RobotFactory(team=other, number=1))
        team_photo = PhotoFactory(robot=None, team=other)
        for photo in (robot_photo, team_photo):
            assert (
                inspector_client.get(_url(team, "photo_image", photo_pk=photo.pk)).status_code
                == 404
            )
            assert (
                inspector_client.post(_url(team, "photo_delete", photo_pk=photo.pk)).status_code
                == 404
            )
        assert Photo.objects.count() == 2

    def test_photo_near_the_form_limit_uploads_past_the_request_limits(
        self, inspector_client, team, settings
    ):
        """The explicit request limits must not shrink what PhotoForm accepts:
        files are spooled to disk past FILE_UPLOAD_MAX_MEMORY_SIZE, never refused."""
        noise = Image.frombytes("RGB", (1800, 1700), os.urandom(1800 * 1700 * 3))
        upload = _upload(noise, compress_level=0)
        assert upload.size > settings.FILE_UPLOAD_MAX_MEMORY_SIZE
        assert upload.size > settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        assert upload.size < PhotoForm.MAX_IMAGE_BYTES
        resp = _post(inspector_client, team, upload)
        assert resp.status_code == 302
        assert Photo.objects.filter(robot=team.robots.get(number=1)).exists()

    def test_oversize_form_fields_are_refused(self, inspector_client, team, settings):
        caption = "x" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1)
        resp = _post(inspector_client, team, caption=caption)
        assert resp.status_code == 400
        assert not Photo.objects.exists()

    def test_oversize_upload_is_rejected(self, inspector_client, team, monkeypatch):
        monkeypatch.setattr(PhotoForm, "MAX_IMAGE_BYTES", 10)
        resp = _post(inspector_client, team, follow=True)
        assert "too large" in resp.content.decode()
        assert not Photo.objects.exists()

    def test_non_image_and_unsupported_format_are_rejected(self, inspector_client, team):
        junk = SimpleUploadedFile("robot.jpg", b"not an image", "image/jpeg")
        resp = _post(inspector_client, team, junk)
        assert resp.status_code == 302
        gif = _upload(Image.new("RGB", (10, 10)), "robot.gif", "GIF")
        resp = _post(inspector_client, team, gif, follow=True)
        assert "JPEG, PNG or WebP" in resp.content.decode()
        assert not Photo.objects.exists()

    def test_undecodable_upload_is_rejected(self, inspector_client, team):
        # A truncated JPEG passes the header checks but fails the full decode.
        full = _upload(Image.new("RGB", (400, 400), "red"), fmt="JPEG").read()
        upload = SimpleUploadedFile("robot.jpg", full[: len(full) // 2], "image/jpeg")
        resp = _post(inspector_client, team, upload, follow=True)
        assert "Upload a valid image file." in resp.content.decode()
        assert not Photo.objects.exists()

    def test_upload_404s_outside_the_profile(self, inspector_client, team):
        unprofiled = TeamFactory(league=LeagueFactory(tournament=team.league.tournament))
        for target, number in ((unprofiled, 1), (team, 7)):
            resp = _post(inspector_client, target, robot=number)
            assert resp.status_code == 404
            assert not target.robots.exists()
        assert not Photo.objects.exists()

    def test_delete_message_and_redirect(self, inspector_client, team):
        _post(inspector_client, team)
        photo = Photo.objects.get()
        resp = inspector_client.post(_url(team, "photo_delete", photo_pk=photo.pk), follow=True)
        assert resp.redirect_chain[-1][0] == _page(team)
        assert "Photo deleted." in resp.content.decode()
        assert not Photo.objects.exists()


class TestThumbnailCleanupAndBackfill:
    def test_deleting_a_photo_removes_both_files(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        _post(inspector_client, team)
        photo = Photo.objects.get()
        files = [pathlib.Path(photo.image.path), pathlib.Path(photo.thumbnail.path)]
        with django_capture_on_commit_callbacks(execute=True):
            photo.delete()
        assert not any(f.exists() for f in files)


class TestStorageCleanup:
    def test_ui_and_cascade_deletes_remove_files(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        photo = PhotoFactory(robot__team=team, robot__number=1)
        stored = pathlib.Path(photo.image.path)
        with django_capture_on_commit_callbacks(execute=True):
            resp = inspector_client.post(_url(team, "photo_delete", photo_pk=photo.pk))
        assert resp.status_code == 302
        assert not Photo.objects.exists()
        assert not stored.exists()

        photo = PhotoFactory(robot=team.robots.get())
        stored = pathlib.Path(photo.image.path)
        with django_capture_on_commit_callbacks(execute=True):
            photo.robot.delete()
        assert not stored.exists()

    def test_deleting_a_team_photo_removes_its_file(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        photo = PhotoFactory(robot=None, team=team)
        stored = pathlib.Path(photo.image.path)
        with django_capture_on_commit_callbacks(execute=True):
            inspector_client.post(_url(team, "photo_delete", photo_pk=photo.pk))
        assert not Photo.objects.exists() and not stored.exists()


def test_photo_forms_offer_a_camera_field_and_a_plain_file_field(inspector_client, team):
    page = inspector_client.get(_page(team)).content.decode()
    # The team photo block and the robot's: each form has a camera field and a plain file field.
    assert page.count('capture="environment"') == 2
    assert page.count("data-photo-input") == 4
