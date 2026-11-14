"""Robot photos: upload normalisation, authorised serving, and storage cleanup."""

import datetime
import hashlib
import io
import os
import pathlib
import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from inspection.forms import PhotoForm
from inspection.models import Photo
from inspection.photos import ROBOT_PHOTO_THUMB_EDGE
from inspection.service import tournament_today
from inspection.tests.factories import LeagueInspectionFactory, PhotoFactory
from inspection.tests.test_photos import _gps_jpeg, _pixels_equal, _png, _upload
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


@pytest.fixture
def team(league):
    LeagueInspectionFactory(league=league, robots_per_team=1)
    return TeamFactory(league=league)


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


def _url(team, name, number=1, **extra):
    kwargs = {
        "slug": team.league.tournament.slug,
        "abbrev": team.league.abbrev,
        "team_pk": team.pk,
        "number": number,
    }
    return reverse(f"soccer:{name}", kwargs={**kwargs, **extra})


def _post(client, team, slot, upload=None, **extra):
    return client.post(
        _url(team, "robot_photo_upload"),
        {"image": upload or _png(), "slot": slot, **extra},
    )


class TestUploadAndServe:
    def test_stored_original_has_no_gps_and_the_same_pixels(self, inspector_client, team):
        raw = _gps_jpeg(orientation=6)
        upload = SimpleUploadedFile("gps.jpg", raw, content_type="image/jpeg")
        assert _post(inspector_client, team, "top", upload).status_code == 302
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
        resp = _post(inspector_client, team, "front", upload)
        assert resp.status_code == 302
        assert resp["Location"].endswith("?saved=front#photo-front")
        photo = Photo.objects.get(robot=team.robots.get(number=1))
        assert photo.slot == "front"
        assert photo.photo_date == tournament_today(team.league.tournament)
        with photo.image.open("rb") as stored:
            assert hashlib.sha256(stored.read()).hexdigest() == digest
        with photo.thumbnail.open("rb") as thumb_file, Image.open(thumb_file) as thumb:
            assert max(thumb.size) <= ROBOT_PHOTO_THUMB_EDGE
        assert "thumbs/" in photo.thumbnail.name

    def test_message_names_the_slot_and_the_tile_flashes(self, inspector_client, team):
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": _png(), "slot": "front"}, follow=True
        )
        page = resp.content.decode()
        assert "Front photo saved." in page
        assert 'id="photo-front"' in page
        assert re.search(r'class="photo-tile just-saved"\s+id="photo-front"', page)
        assert 'class="photo-tile" id="photo-top"' in page

    def test_reduced_copy_is_mentioned(self, inspector_client, team):
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"),
            {"image": _png(), "slot": "top", "reduced": "1"},
            follow=True,
        )
        assert "a reduced copy: the original was over 20 MB" in resp.content.decode()

    def test_standard_slot_replaces_and_other_accumulates(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            _post(inspector_client, team, "top")
        first = Photo.objects.get()
        old_files = [pathlib.Path(first.image.path), pathlib.Path(first.thumbnail.path)]
        assert all(f.exists() for f in old_files)
        with django_capture_on_commit_callbacks(execute=True):
            _post(inspector_client, team, "top")
        second = Photo.objects.get()
        assert second.pk != first.pk
        assert not any(f.exists() for f in old_files)
        _post(inspector_client, team, "other")
        _post(inspector_client, team, "other")
        assert Photo.objects.filter(slot="other").count() == 2
        assert Photo.objects.count() == 3

    def test_missing_slot_defaults_to_other(self, inspector_client, team):
        inspector_client.post(_url(team, "robot_photo_upload"), {"image": _png()})
        assert Photo.objects.get().slot == "other"

    def test_page_shows_thumbnails_not_media_urls_and_numbers_others(self, inspector_client, team):
        _post(inspector_client, team, "bottom")
        _post(inspector_client, team, "other", caption="side")
        _post(inspector_client, team, "other", caption="rear")
        page = inspector_client.get(_url(team, "robot_inspection")).content.decode()
        bottom, *_others = Photo.objects.order_by("pk")
        assert _url(team, "robot_photo_image", photo_pk=bottom.pk) + "?variant=thumb" in page
        assert 'class="photo-num">1</span> <span class="muted">side' in page
        assert 'class="photo-num">2</span> <span class="muted">rear' in page
        assert bottom.image.url not in page
        assert page.index('id="photos"') < page.index('id="checklist"') < page.index(">Modules<")

    def test_thumb_variant_serves_thumbnail_and_falls_back_to_original(
        self, inspector_client, team
    ):
        big = _upload(Image.new("RGB", (1600, 900), "red"), "x.jpg", "JPEG")
        _post(inspector_client, team, "top", big)
        photo = Photo.objects.get()
        full = inspector_client.get(_url(team, "robot_photo_image", photo_pk=photo.pk))
        thumb = inspector_client.get(
            _url(team, "robot_photo_image", photo_pk=photo.pk), {"variant": "thumb"}
        )
        with Image.open(io.BytesIO(b"".join(full.streaming_content))) as image:
            assert image.size == (1600, 900)
        with Image.open(io.BytesIO(b"".join(thumb.streaming_content))) as image:
            assert max(image.size) <= ROBOT_PHOTO_THUMB_EDGE
        legacy = PhotoFactory(robot=photo.robot, slot="other")
        served = inspector_client.get(
            _url(team, "robot_photo_image", photo_pk=legacy.pk), {"variant": "thumb"}
        )
        with Image.open(io.BytesIO(b"".join(served.streaming_content))) as image:
            assert image.size == (10, 10)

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
        resp = inspector_client.post(_url(team, "robot_photo_upload"), {"image": upload})
        assert resp.status_code == 302
        assert Photo.objects.filter(robot=team.robots.get(number=1)).exists()

    def test_oversize_form_fields_are_refused(self, inspector_client, team, settings):
        caption = "x" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1)
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": _png(), "caption": caption}
        )
        assert resp.status_code == 400
        assert not Photo.objects.exists()

    def test_oversize_upload_is_rejected(self, inspector_client, team, monkeypatch):
        monkeypatch.setattr(PhotoForm, "MAX_IMAGE_BYTES", 10)
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": _png(), "slot": "top"}, follow=True
        )
        assert "too large" in resp.content.decode()
        assert not Photo.objects.exists()

    def test_non_image_and_unsupported_format_are_rejected(self, inspector_client, team):
        junk = SimpleUploadedFile("robot.jpg", b"not an image", "image/jpeg")
        resp = _post(inspector_client, team, "top", junk)
        assert resp.status_code == 302
        gif = _upload(Image.new("RGB", (10, 10)), "robot.gif", "GIF")
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": gif, "slot": "top"}, follow=True
        )
        assert "JPEG, PNG or WebP" in resp.content.decode()
        assert not Photo.objects.exists()

    def test_undecodable_upload_is_rejected(self, inspector_client, team):
        # A truncated JPEG passes the header checks but fails the full decode.
        full = _upload(Image.new("RGB", (400, 400), "red"), fmt="JPEG").read()
        upload = SimpleUploadedFile("robot.jpg", full[: len(full) // 2], "image/jpeg")
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": upload, "slot": "top"}, follow=True
        )
        assert "Upload a valid image file." in resp.content.decode()
        assert not Photo.objects.exists()

    def test_upload_404s_outside_the_profile(self, inspector_client, team):
        unprofiled = TeamFactory(league=LeagueFactory(tournament=team.league.tournament))
        for target, number in ((unprofiled, 1), (team, 7)):
            resp = inspector_client.post(
                _url(target, "robot_photo_upload", number), {"image": _png()}
            )
            assert resp.status_code == 404
            assert not target.robots.exists()

    def test_delete_message_names_the_slot(self, inspector_client, team):
        _post(inspector_client, team, "bottom")
        photo = Photo.objects.get()
        resp = inspector_client.post(
            _url(team, "robot_photo_delete", photo_pk=photo.pk), follow=True
        )
        assert "Bottom photo deleted." in resp.content.decode()

    def test_past_day_view_shows_that_days_photos_read_only(self, inspector_client, team):
        _post(inspector_client, team, "front")
        photo = Photo.objects.get()
        yesterday = photo.photo_date - datetime.timedelta(days=1)
        with unlogged_writes("test data: the photo is moved to yesterday"):
            Photo.objects.filter(pk=photo.pk).update(photo_date=yesterday)
        page = inspector_client.get(
            _url(team, "robot_inspection"), {"date": yesterday.isoformat()}
        ).content.decode()
        assert "variant=thumb" in page
        assert "data-robot-photo-upload" not in page
        today_page = inspector_client.get(_url(team, "robot_inspection")).content.decode()
        assert "variant=thumb" not in today_page


class TestThumbnailCleanupAndBackfill:
    def test_deleting_a_photo_removes_both_files(
        self, inspector_client, team, django_capture_on_commit_callbacks
    ):
        _post(inspector_client, team, "top")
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
            resp = inspector_client.post(_url(team, "robot_photo_delete", photo_pk=photo.pk))
        assert resp.status_code == 302
        assert not Photo.objects.exists()
        assert not stored.exists()

        photo = PhotoFactory(robot=team.robots.get())
        stored = pathlib.Path(photo.image.path)
        with django_capture_on_commit_callbacks(execute=True):
            photo.robot.delete()
        assert not stored.exists()


def test_photo_forms_offer_a_camera_field_and_a_plain_file_field(inspector_client, team):
    page = inspector_client.get(_url(team, "robot_inspection")).content.decode()
    # Three slots and "other": each form has a camera field and a plain file field.
    assert page.count('capture="environment"') == 4
    assert page.count("data-robot-photo-input") == 8
