"""Robot photos: upload normalisation, authorised serving, and storage cleanup."""

import io
import logging
import os
import pathlib

import pytest
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse
from PIL import Image

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from soccer.inspection_forms import RobotPhotoForm
from soccer.inspection_photos import ROBOT_PHOTO_MAX_EDGE, normalize_robot_photo_upload
from soccer.models import RobotPhoto
from soccer.tests.factories import LeagueInspectionProfileFactory, RobotPhotoFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def team(league):
    LeagueInspectionProfileFactory(league=league, robots_per_team=1)
    return TeamFactory(league=league)


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


def _upload(image, name="robot.png", fmt="PNG", **save_kwargs):
    buf = io.BytesIO()
    image.save(buf, format=fmt, **save_kwargs)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f"image/{fmt.lower()}")


def _png(name="robot.png"):
    return _upload(Image.new("RGB", (10, 10), "red"), name)


def _url(team, name, number=1, **extra):
    kwargs = {
        "slug": team.league.tournament.slug,
        "abbrev": team.league.abbrev,
        "team_pk": team.pk,
        "number": number,
    }
    return reverse(f"soccer:{name}", kwargs={**kwargs, **extra})


class TestNormalisation:
    def test_large_photo_becomes_bounded_smaller_jpeg(self):
        upload = _upload(Image.new("RGB", (2600, 1800), "red"), "big.jpg", "JPEG", quality=95)
        normalized = normalize_robot_photo_upload(upload)
        assert normalized.name == "big.jpg"
        assert normalized.size < upload.size
        with Image.open(normalized) as stored:
            assert stored.format == "JPEG"
            assert max(stored.size) <= ROBOT_PHOTO_MAX_EDGE

    def test_exif_orientation_is_applied(self):
        image = Image.new("RGB", (120, 60), "blue")
        exif = image.getexif()
        exif[274] = 6  # rotate 90 degrees clockwise on display
        upload = _upload(image, "sideways.jpg", "JPEG", exif=exif.tobytes())
        with Image.open(normalize_robot_photo_upload(upload)) as stored:
            assert stored.size == (60, 120)
            assert stored.getexif().get(274) is None

    def test_palette_transparency_composites_on_white(self):
        palette = Image.new("P", (20, 20))
        palette.putpalette([255, 0, 0, 0, 255, 0] + [0] * (256 * 3 - 6))  # 0 red, 1 green
        for x in range(10, 20):
            for y in range(20):
                palette.putpixel((x, y), 1)
        palette.info["transparency"] = 0
        with Image.open(normalize_robot_photo_upload(_upload(palette))) as stored:
            assert min(stored.convert("RGB").getpixel((2, 2))) > 200

    def test_unsanitisable_filename_falls_back(self):
        assert normalize_robot_photo_upload(_png("\U0001f600.png")).name == "robot-photo.jpg"


class TestUploadAndServe:
    def test_inspector_uploads_and_views_photo(self, inspector_client, team):
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": _png(), "caption": "front"}
        )
        assert resp.status_code == 302
        photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
        assert photo.image.name.endswith(".jpg")

        served = inspector_client.get(_url(team, "robot_photo_image", photo_pk=photo.pk))
        assert served.status_code == 200
        with Image.open(io.BytesIO(b"".join(served.streaming_content))) as image:
            assert image.format == "JPEG"

        page = inspector_client.get(_url(team, "robot_inspection")).content.decode()
        assert _url(team, "robot_photo_image", photo_pk=photo.pk) in page
        assert photo.image.url not in page

    def test_photo_near_the_form_limit_uploads_past_the_request_limits(
        self, inspector_client, team, settings
    ):
        """The explicit request limits must not shrink what RobotPhotoForm accepts:
        files are spooled to disk past FILE_UPLOAD_MAX_MEMORY_SIZE, never refused."""
        noise = Image.frombytes("RGB", (1800, 1700), os.urandom(1800 * 1700 * 3))
        upload = _upload(noise, compress_level=0)
        assert upload.size > settings.FILE_UPLOAD_MAX_MEMORY_SIZE
        assert upload.size > settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        assert upload.size < RobotPhotoForm.MAX_IMAGE_BYTES
        resp = inspector_client.post(_url(team, "robot_photo_upload"), {"image": upload})
        assert resp.status_code == 302
        assert RobotPhoto.objects.filter(robot=team.robots.get(number=1)).exists()

    def test_oversize_form_fields_are_refused(self, inspector_client, team, settings):
        caption = "x" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1)
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": _png(), "caption": caption}
        )
        assert resp.status_code == 400
        assert not RobotPhoto.objects.exists()

    def test_oversize_upload_is_rejected(self, inspector_client, team, monkeypatch):
        monkeypatch.setattr(RobotPhotoForm, "MAX_IMAGE_BYTES", 10)
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": _png()}, follow=True
        )
        assert "too large" in resp.content.decode()
        assert not RobotPhoto.objects.exists()

    def test_undecodable_upload_is_rejected(self, inspector_client, team):
        # A truncated JPEG passes ImageField's header check but fails the full decode.
        full = _upload(Image.new("RGB", (400, 400), "red"), fmt="JPEG").read()
        upload = SimpleUploadedFile("robot.jpg", full[: len(full) // 2], "image/jpeg")
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": upload}, follow=True
        )
        assert "Upload a valid image file." in resp.content.decode()
        assert not RobotPhoto.objects.exists()

    def test_upload_404s_outside_the_profile(self, inspector_client, team):
        unprofiled = TeamFactory(league=LeagueFactory(tournament=team.league.tournament))
        for target, number in ((unprofiled, 1), (team, 7)):
            resp = inspector_client.post(
                _url(target, "robot_photo_upload", number), {"image": _png()}
            )
            assert resp.status_code == 404
            assert not target.robots.exists()


class TestStorageCleanup:
    def test_ui_and_cascade_deletes_remove_files(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        photo = RobotPhotoFactory(robot__team=team, robot__number=1)
        stored = pathlib.Path(photo.image.path)
        with django_capture_on_commit_callbacks(execute=True):
            resp = inspector_client.post(_url(team, "robot_photo_delete", photo_pk=photo.pk))
        assert resp.status_code == 302
        assert not RobotPhoto.objects.exists()
        assert not stored.exists()

        photo = RobotPhotoFactory(robot=team.robots.get())
        stored = pathlib.Path(photo.image.path)
        with django_capture_on_commit_callbacks(execute=True):
            photo.robot.delete()
        assert not stored.exists()

    def test_rolled_back_delete_keeps_file(self):
        photo = RobotPhotoFactory()
        pk, stored = photo.pk, pathlib.Path(photo.image.path)
        with pytest.raises(RuntimeError), transaction.atomic():
            photo.delete()
            raise RuntimeError
        assert RobotPhoto.objects.filter(pk=pk).exists()
        assert stored.exists()

    def test_storage_failure_is_logged_not_raised(
        self, monkeypatch, caplog, django_capture_on_commit_callbacks
    ):
        photo = RobotPhotoFactory()

        def fail(storage, name):
            raise OSError("storage unavailable")

        monkeypatch.setattr(FileSystemStorage, "delete", fail)
        with (
            caplog.at_level(logging.WARNING, logger="core.storage"),
            django_capture_on_commit_callbacks(execute=True),
        ):
            photo.delete()
        assert not RobotPhoto.objects.exists()
        assert "Failed to delete robot photo file" in caplog.text
