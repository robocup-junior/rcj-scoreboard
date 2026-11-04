"""Robot photos: upload normalisation, authorised serving, and storage cleanup."""

import datetime
import hashlib
import io
import logging
import os
import pathlib
import re

import pytest
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.urls import reverse
from PIL import Image, ImageChops
from PIL.PngImagePlugin import PngInfo

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from soccer.inspection import tournament_today
from soccer.inspection_forms import RobotPhotoForm
from soccer.inspection_photos import (
    ROBOT_PHOTO_MAX_BYTES,
    ROBOT_PHOTO_THUMB_EDGE,
    make_thumbnail,
    strip_metadata,
    validate_original,
)
from soccer.models import RobotPhoto
from soccer.tests.factories import LeagueInspectionProfileFactory, RobotPhotoFactory
from tests.audit_guard import unlogged_writes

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


class TestOriginalAndThumbnail:
    def test_validate_original_accepts_and_leaves_bytes(self):
        upload = _upload(Image.new("RGB", (40, 30), "red"), "a.jpg", "JPEG")
        before = hashlib.sha256(upload.read()).hexdigest()
        validate_original(upload)
        assert hashlib.sha256(upload.read()).hexdigest() == before

    def test_validate_original_rejects_other_formats_and_non_images(self):
        with pytest.raises(ValidationError, match="JPEG, PNG or WebP"):
            validate_original(_upload(Image.new("RGB", (10, 10)), "a.gif", "GIF"))
        with pytest.raises(ValidationError, match="valid image"):
            validate_original(SimpleUploadedFile("a.jpg", b"not an image", "image/jpeg"))

    def test_validate_original_enforces_the_20_mb_limit(self):
        assert ROBOT_PHOTO_MAX_BYTES == 20 * 1024 * 1024
        big = SimpleUploadedFile("a.jpg", b"x" * (ROBOT_PHOTO_MAX_BYTES + 1), "image/jpeg")
        with pytest.raises(ValidationError, match="maximum 20 MB"):
            validate_original(big)

    def test_decompression_bomb_is_rejected(self, monkeypatch):
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
        with pytest.raises(ValidationError, match="too many pixels"):
            validate_original(_upload(Image.new("RGB", (100, 100)), "bomb.png"))

    def test_large_photo_thumbnail_is_bounded_jpeg(self):
        upload = _upload(Image.new("RGB", (2600, 1800), "red"), "big.jpg", "JPEG", quality=95)
        thumb = make_thumbnail(upload)
        assert thumb.name == "big.jpg"
        assert thumb.size < upload.size
        with Image.open(thumb) as stored:
            assert stored.format == "JPEG"
            assert max(stored.size) <= ROBOT_PHOTO_THUMB_EDGE

    def test_exif_orientation_is_applied(self):
        image = Image.new("RGB", (120, 60), "blue")
        exif = image.getexif()
        exif[274] = 6  # rotate 90 degrees clockwise on display
        upload = _upload(image, "sideways.jpg", "JPEG", exif=exif.tobytes())
        with Image.open(make_thumbnail(upload)) as stored:
            assert stored.size == (60, 120)
            assert stored.getexif().get(274) is None

    def test_palette_transparency_composites_on_white(self):
        palette = Image.new("P", (20, 20))
        palette.putpalette([255, 0, 0, 0, 255, 0] + [0] * (256 * 3 - 6))  # 0 red, 1 green
        for x in range(10, 20):
            for y in range(20):
                palette.putpixel((x, y), 1)
        palette.info["transparency"] = 0
        with Image.open(make_thumbnail(_upload(palette))) as stored:
            assert min(stored.convert("RGB").getpixel((2, 2))) > 200

    def test_unsanitisable_filename_falls_back(self):
        assert make_thumbnail(_png("\U0001f600.png")).name == "robot-photo.jpg"


def _post(client, team, slot, upload=None, **extra):
    return client.post(
        _url(team, "robot_photo_upload"),
        {"image": upload or _png(), "slot": slot, **extra},
    )


def _gps_jpeg(orientation=1):
    """A noisy JPEG carrying GPS, camera make and (optionally) orientation EXIF, plus a comment."""
    image = Image.effect_noise((64, 48), 80).convert("RGB")
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    if orientation != 1:
        exif[0x0112] = orientation
    exif.get_ifd(0x8825).update({1: "N", 2: (48.0, 51.0, 24.0), 3: "E", 4: (2.0, 17.0, 40.0)})
    buf = io.BytesIO()
    image.save(buf, "JPEG", exif=exif, comment=b"hello", quality=90)
    return buf.getvalue()


def _pixels_equal(a: bytes, b: bytes) -> bool:
    with Image.open(io.BytesIO(a)) as x, Image.open(io.BytesIO(b)) as y:
        return (
            x.size == y.size
            and ImageChops.difference(x.convert("RGB"), y.convert("RGB")).getbbox() is None
        )


class TestStripMetadata:
    def test_jpeg_loses_gps_and_keeps_pixels(self):
        raw = _gps_jpeg()
        assert b"SecretCam" in raw
        clean = strip_metadata(raw)
        with Image.open(io.BytesIO(clean)) as im:
            assert not im.getexif().get_ifd(0x8825)
            assert not im.getexif()
            assert "comment" not in im.info
        assert b"SecretCam" not in clean
        assert _pixels_equal(raw, clean)
        # Lossless: the compressed scan data is byte-identical.
        sos = raw.index(b"\xff\xda")
        assert clean.endswith(raw[sos:])
        assert strip_metadata(clean) == clean

    def test_orientation_tag_is_kept_alone(self):
        clean = strip_metadata(_gps_jpeg(orientation=6))
        with Image.open(io.BytesIO(clean)) as im:
            assert dict(im.getexif()) == {0x0112: 6}
            assert im.size == (64, 48)
        assert strip_metadata(clean) == clean

    def test_png_text_chunks_are_removed(self):
        info = PngInfo()
        info.add_text("Comment", "secret")
        info.add_itxt("Author", "somebody")
        buf = io.BytesIO()
        Image.effect_noise((20, 20), 60).convert("RGB").save(buf, "PNG", pnginfo=info)
        raw = buf.getvalue()
        assert b"secret" in raw
        clean = strip_metadata(raw)
        assert b"secret" not in clean and b"somebody" not in clean
        with Image.open(io.BytesIO(clean)) as im:
            assert not im.text
        assert _pixels_equal(raw, clean)
        assert strip_metadata(clean) == clean

    def test_webp_exif_is_removed_and_orientation_kept(self):
        exif = Image.Exif()
        exif[0x010F] = "SecretCam"
        exif[0x0112] = 3
        buf = io.BytesIO()
        Image.effect_noise((33, 21), 60).convert("RGB").save(buf, "WEBP", lossless=True, exif=exif)
        clean = strip_metadata(buf.getvalue())
        assert b"SecretCam" not in clean
        with Image.open(io.BytesIO(clean)) as im:
            assert dict(im.getexif()) == {0x0112: 3}
        assert _pixels_equal(buf.getvalue(), clean)
        assert strip_metadata(clean) == clean

    def test_garbage_is_rejected(self):
        for data in (b"", b"not an image", _gps_jpeg()[:-30]):
            with pytest.raises(ValueError):
                strip_metadata(data)


class TestUploadAndServe:
    def test_stored_original_has_no_gps_and_the_same_pixels(self, inspector_client, team):
        raw = _gps_jpeg(orientation=6)
        upload = SimpleUploadedFile("gps.jpg", raw, content_type="image/jpeg")
        assert _post(inspector_client, team, "top", upload).status_code == 302
        photo = RobotPhoto.objects.get()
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
        photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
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
        first = RobotPhoto.objects.get()
        old_files = [pathlib.Path(first.image.path), pathlib.Path(first.thumbnail.path)]
        assert all(f.exists() for f in old_files)
        with django_capture_on_commit_callbacks(execute=True):
            _post(inspector_client, team, "top")
        second = RobotPhoto.objects.get()
        assert second.pk != first.pk
        assert not any(f.exists() for f in old_files)
        _post(inspector_client, team, "other")
        _post(inspector_client, team, "other")
        assert RobotPhoto.objects.filter(slot="other").count() == 2
        assert RobotPhoto.objects.count() == 3

    def test_missing_slot_defaults_to_other(self, inspector_client, team):
        inspector_client.post(_url(team, "robot_photo_upload"), {"image": _png()})
        assert RobotPhoto.objects.get().slot == "other"

    def test_page_shows_thumbnails_not_media_urls_and_numbers_others(self, inspector_client, team):
        _post(inspector_client, team, "bottom")
        _post(inspector_client, team, "other", caption="side")
        _post(inspector_client, team, "other", caption="rear")
        page = inspector_client.get(_url(team, "robot_inspection")).content.decode()
        bottom, *_others = RobotPhoto.objects.order_by("pk")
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
        photo = RobotPhoto.objects.get()
        full = inspector_client.get(_url(team, "robot_photo_image", photo_pk=photo.pk))
        thumb = inspector_client.get(
            _url(team, "robot_photo_image", photo_pk=photo.pk), {"variant": "thumb"}
        )
        with Image.open(io.BytesIO(b"".join(full.streaming_content))) as image:
            assert image.size == (1600, 900)
        with Image.open(io.BytesIO(b"".join(thumb.streaming_content))) as image:
            assert max(image.size) <= ROBOT_PHOTO_THUMB_EDGE
        legacy = RobotPhotoFactory(robot=photo.robot, slot="other")
        served = inspector_client.get(
            _url(team, "robot_photo_image", photo_pk=legacy.pk), {"variant": "thumb"}
        )
        with Image.open(io.BytesIO(b"".join(served.streaming_content))) as image:
            assert image.size == (10, 10)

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
            _url(team, "robot_photo_upload"), {"image": _png(), "slot": "top"}, follow=True
        )
        assert "too large" in resp.content.decode()
        assert not RobotPhoto.objects.exists()

    def test_non_image_and_unsupported_format_are_rejected(self, inspector_client, team):
        junk = SimpleUploadedFile("robot.jpg", b"not an image", "image/jpeg")
        resp = _post(inspector_client, team, "top", junk)
        assert resp.status_code == 302
        gif = _upload(Image.new("RGB", (10, 10)), "robot.gif", "GIF")
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": gif, "slot": "top"}, follow=True
        )
        assert "JPEG, PNG or WebP" in resp.content.decode()
        assert not RobotPhoto.objects.exists()

    def test_undecodable_upload_is_rejected(self, inspector_client, team):
        # A truncated JPEG passes the header checks but fails the full decode.
        full = _upload(Image.new("RGB", (400, 400), "red"), fmt="JPEG").read()
        upload = SimpleUploadedFile("robot.jpg", full[: len(full) // 2], "image/jpeg")
        resp = inspector_client.post(
            _url(team, "robot_photo_upload"), {"image": upload, "slot": "top"}, follow=True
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

    def test_delete_message_names_the_slot(self, inspector_client, team):
        _post(inspector_client, team, "bottom")
        photo = RobotPhoto.objects.get()
        resp = inspector_client.post(
            _url(team, "robot_photo_delete", photo_pk=photo.pk), follow=True
        )
        assert "Bottom photo deleted." in resp.content.decode()

    def test_past_day_view_shows_that_days_photos_read_only(self, inspector_client, team):
        _post(inspector_client, team, "front")
        photo = RobotPhoto.objects.get()
        yesterday = photo.photo_date - datetime.timedelta(days=1)
        with unlogged_writes("test data: the photo is moved to yesterday"):
            RobotPhoto.objects.filter(pk=photo.pk).update(photo_date=yesterday)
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
        photo = RobotPhoto.objects.get()
        files = [pathlib.Path(photo.image.path), pathlib.Path(photo.thumbnail.path)]
        with django_capture_on_commit_callbacks(execute=True):
            photo.delete()
        assert not any(f.exists() for f in files)

    def test_backfill_creates_missing_thumbnails_and_is_idempotent(self):
        photo = RobotPhotoFactory()
        original = pathlib.Path(photo.image.path).read_bytes()
        out = io.StringIO()
        call_command("backfill_robot_photo_thumbnails", "--dry-run", stdout=out)
        assert "Would create 1" in out.getvalue()
        assert not RobotPhoto.objects.get().thumbnail

        call_command("backfill_robot_photo_thumbnails", stdout=out)
        photo.refresh_from_db()
        assert photo.thumbnail.name.endswith(".jpg")
        assert pathlib.Path(photo.image.path).read_bytes() == original
        name = photo.thumbnail.name
        out = io.StringIO()
        call_command("backfill_robot_photo_thumbnails", stdout=out)
        assert "Created 0" in out.getvalue()
        photo.refresh_from_db()
        assert photo.thumbnail.name == name

    def test_strip_backfill_cleans_stored_originals_and_is_idempotent(self):
        photo = RobotPhotoFactory()
        raw = _gps_jpeg()
        path = pathlib.Path(photo.image.path)
        path.write_bytes(raw)
        out = io.StringIO()
        call_command("strip_robot_photo_metadata", "--dry-run", stdout=out)
        assert "Would strip 1" in out.getvalue()
        assert path.read_bytes() == raw
        call_command("strip_robot_photo_metadata", stdout=io.StringIO())
        assert b"SecretCam" not in path.read_bytes()
        assert _pixels_equal(raw, path.read_bytes())
        out = io.StringIO()
        call_command("strip_robot_photo_metadata", stdout=out)
        assert "Stripped 0" in out.getvalue()

    def test_strip_once_ignores_a_missing_file_and_leaves_a_marker(self, settings):
        photo = RobotPhotoFactory()
        pathlib.Path(photo.image.path).unlink()
        out = io.StringIO()
        call_command("strip_robot_photo_metadata", "--once", stdout=out)
        assert "1 missing" in out.getvalue()
        marker = pathlib.Path(settings.MEDIA_ROOT) / ".photo-metadata-stripped-v1"
        assert marker.exists()
        out = io.StringIO()
        call_command("strip_robot_photo_metadata", "--once", stdout=out)
        assert "skipping" in out.getvalue()

    def test_backfill_reports_unreadable_originals(self):
        photo = RobotPhotoFactory()
        pathlib.Path(photo.image.path).write_bytes(b"broken")
        with pytest.raises(CommandError):
            call_command(
                "backfill_robot_photo_thumbnails", stdout=io.StringIO(), stderr=io.StringIO()
            )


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


def test_photo_forms_offer_a_camera_field_and_a_plain_file_field(inspector_client, team):
    page = inspector_client.get(_url(team, "robot_inspection")).content.decode()
    # Three slots and "other": each form has a camera field and a plain file field.
    assert page.count('capture="environment"') == 4
    assert page.count("data-robot-photo-input") == 8
