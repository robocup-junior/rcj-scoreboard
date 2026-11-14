"""Photos: upload normalisation, metadata stripping, thumbnails, backfill commands, storage cleanup."""

import hashlib
import io
import logging
import pathlib

import pytest
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from PIL import Image, ImageChops
from PIL.PngImagePlugin import PngInfo

from inspection.models import Photo
from inspection.photos import (
    ROBOT_PHOTO_MAX_BYTES,
    ROBOT_PHOTO_THUMB_EDGE,
    make_thumbnail,
    strip_metadata,
    validate_original,
)
from inspection.tests.factories import PhotoFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


def _upload(image, name="robot.png", fmt="PNG", **save_kwargs):
    buf = io.BytesIO()
    image.save(buf, format=fmt, **save_kwargs)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f"image/{fmt.lower()}")


def _png(name="robot.png"):
    return _upload(Image.new("RGB", (10, 10), "red"), name)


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


class TestBackfillCommands:
    def test_backfill_creates_missing_thumbnails_and_is_idempotent(self):
        photo = PhotoFactory()
        original = pathlib.Path(photo.image.path).read_bytes()
        out = io.StringIO()
        call_command("backfill_robot_photo_thumbnails", "--dry-run", stdout=out)
        assert "Would create 1" in out.getvalue()
        assert not Photo.objects.get().thumbnail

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
        photo = PhotoFactory()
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
        photo = PhotoFactory()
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
        photo = PhotoFactory()
        pathlib.Path(photo.image.path).write_bytes(b"broken")
        with pytest.raises(CommandError):
            call_command(
                "backfill_robot_photo_thumbnails", stdout=io.StringIO(), stderr=io.StringIO()
            )


class TestStorageCleanup:
    def test_rolled_back_delete_keeps_file(self):
        photo = PhotoFactory()
        pk, stored = photo.pk, pathlib.Path(photo.image.path)
        with pytest.raises(RuntimeError), transaction.atomic():
            photo.delete()
            raise RuntimeError
        assert Photo.objects.filter(pk=pk).exists()
        assert stored.exists()

    def test_storage_failure_is_logged_not_raised(
        self, monkeypatch, caplog, django_capture_on_commit_callbacks
    ):
        photo = PhotoFactory()

        def fail(storage, name):
            raise OSError("storage unavailable")

        monkeypatch.setattr(FileSystemStorage, "delete", fail)
        with (
            caplog.at_level(logging.WARNING, logger="core.storage"),
            django_capture_on_commit_callbacks(execute=True),
        ):
            photo.delete()
        assert not Photo.objects.exists()
        assert "Failed to delete inspection photo file" in caplog.text
