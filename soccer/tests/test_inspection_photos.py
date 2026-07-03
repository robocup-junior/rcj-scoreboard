import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import (
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.inspection_forms import RobotPhotoForm
from soccer.inspection_photos import ROBOT_PHOTO_MAX_EDGE
from soccer.models import RobotPhoto
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _png_upload(name="robot.png"):
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile(name, buf.read(), content_type="image/png")


def _jpeg_upload(width=2600, height=1800, color="red", name="robot-original.jpg"):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG", quality=95)
    payload = buf.getvalue()
    return SimpleUploadedFile(name, payload, content_type="image/jpeg"), payload


def _oriented_jpeg_upload():
    buf = io.BytesIO()
    image = Image.new("RGB", (120, 60), "blue")
    exif = image.getexif()
    exif[274] = 6  # Rotate 90 degrees clockwise when displayed.
    image.save(buf, format="JPEG", exif=exif.tobytes(), quality=95)
    return SimpleUploadedFile("sideways.jpg", buf.getvalue(), content_type="image/jpeg")


def _setup():
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def _upload_url(league, team, number=1):
    return reverse(
        "soccer:robot_photo_upload",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": number,
        },
    )


def test_editor_can_upload_photo(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(_upload_url(league, team), {"image": _png_upload(), "caption": "front"})
    assert resp.status_code in (302, 303)
    robot = team.robots.get(number=1)
    assert RobotPhoto.objects.filter(robot=robot).count() == 1


def test_upload_normalizes_large_photo_to_bounded_jpeg(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    upload, original_payload = _jpeg_upload()

    resp = client.post(_upload_url(league, team), {"image": upload, "caption": "front"})

    assert resp.status_code in (302, 303)
    photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
    assert photo.image.name.endswith(".jpg")
    stored_path = tmp_path / photo.image.name
    assert stored_path.exists()
    assert stored_path.stat().st_size < len(original_payload)
    with Image.open(stored_path) as stored:
        assert stored.format == "JPEG"
        assert max(stored.size) <= ROBOT_PHOTO_MAX_EDGE


def test_upload_applies_exif_orientation_before_storing(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    resp = client.post(_upload_url(league, team), {"image": _oriented_jpeg_upload()})

    assert resp.status_code in (302, 303)
    photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
    with Image.open(tmp_path / photo.image.name) as stored:
        assert stored.size == (60, 120)
        assert stored.getexif().get(274) is None


def test_editor_can_delete_photo(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    robot = team.robots.get(number=1)
    photo = RobotPhoto.objects.get(robot=robot)
    del_url = reverse(
        "soccer:robot_photo_delete",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
            "photo_pk": photo.pk,
        },
    )
    resp = client.post(del_url)
    assert resp.status_code in (302, 303)
    assert not RobotPhoto.objects.filter(pk=photo.pk).exists()


def test_photo_upload_404_when_league_has_no_profile(client, settings, tmp_path):
    from core.tests.factories import LeagueFactory

    settings.MEDIA_ROOT = tmp_path
    league = LeagueFactory()  # no LeagueInspectionProfile
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    resp = client.post(_upload_url(league, team), {"image": _png_upload()})
    assert resp.status_code == 404
    assert not team.robots.exists()


def test_photo_upload_404_for_out_of_profile_robot_number(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()  # robots_per_team=1
    client.force_login(_editor(league.tournament))
    resp = client.post(_upload_url(league, team, number=7), {"image": _png_upload()})
    assert resp.status_code == 404
    assert not team.robots.filter(number=7).exists()


def _image_url(league, team, photo, number=1):
    return reverse(
        "soccer:robot_photo_image",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": number,
            "photo_pk": photo.pk,
        },
    )


def test_photo_served_to_editor_via_authorized_view(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    upload_resp = client.post(_upload_url(league, team), {"image": _png_upload()})
    assert upload_resp.status_code in (302, 303)
    photo = RobotPhoto.objects.get(robot__team=team)
    resp = client.get(_image_url(league, team, photo))
    assert resp.status_code == 200
    payload = b"".join(resp.streaming_content)
    assert payload[:3] == b"\xff\xd8\xff"
    with Image.open(io.BytesIO(payload)) as served:
        assert served.format == "JPEG"
        served.verify()


def test_photo_not_served_to_anonymous(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    photo = RobotPhoto.objects.get(robot__team=team)
    client.logout()
    resp = client.get(_image_url(league, team, photo))
    # The role guard 404s for unauthorized callers (hides existence).
    assert resp.status_code == 404


def test_robot_page_renders_photo_through_authorized_url(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    photo = RobotPhoto.objects.get(robot__team=team)
    page = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )
    resp = client.get(page)
    assert _image_url(league, team, photo).encode() in resp.content
    assert photo.image.url.encode() not in resp.content


def test_robot_page_wires_photo_upload_enhancer(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    page = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )

    resp = client.get(page)

    assert resp.status_code == 200
    assert b"data-robot-photo-upload" in resp.content
    assert b"data-robot-photo-input" in resp.content
    assert b"data-robot-photo-status" in resp.content
    assert b'aria-live="polite"' in resp.content
    assert b"js/robot_photo_upload.js" in resp.content


def test_deleting_photo_removes_file_from_storage(
    client, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    photo = RobotPhoto.objects.get(robot__team=team)
    stored = photo.image.path
    assert (tmp_path / photo.image.name).exists()
    del_url = reverse(
        "soccer:robot_photo_delete",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
            "photo_pk": photo.pk,
        },
    )
    # Storage cleanup is deferred to transaction.on_commit; execute the
    # captured callbacks the way a real request commit would.
    with django_capture_on_commit_callbacks(execute=True):
        client.post(del_url)
    assert not RobotPhoto.objects.filter(pk=photo.pk).exists()
    import pathlib

    assert not pathlib.Path(stored).exists()


def test_oversize_photo_is_rejected(client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    # Shrink the cap rather than uploading >10 MB of real bytes.
    monkeypatch.setattr(RobotPhotoForm, "MAX_IMAGE_BYTES", 10)
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(_upload_url(league, team), {"image": _png_upload()}, follow=True)
    assert RobotPhoto.objects.count() == 0
    assert b"too large" in resp.content


def test_cascade_delete_removes_photo_file(
    client, settings, tmp_path, django_capture_on_commit_callbacks
):
    """Deleting the robot (admin/recovery path) must clean up photo files
    via the post_delete receiver, not just the UI delete view."""
    import pathlib

    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    photo = RobotPhoto.objects.get(robot__team=team)
    stored = pathlib.Path(photo.image.path)
    assert stored.exists()
    with django_capture_on_commit_callbacks(execute=True):
        photo.robot.delete()  # cascades to RobotPhoto
    assert not RobotPhoto.objects.exists()
    assert not stored.exists()


def test_rolled_back_delete_keeps_photo_file(client, settings, tmp_path):
    """A delete inside a transaction that rolls back must keep the file:
    the post_delete receiver defers storage cleanup to on_commit, so a
    restored row never points at a missing file."""
    import pathlib

    from django.db import transaction

    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    photo = RobotPhoto.objects.get(robot__team=team)
    photo_pk = photo.pk  # delete() nulls the in-memory pk
    stored = pathlib.Path(photo.image.path)

    class _Boom(Exception):
        pass

    with pytest.raises(_Boom), transaction.atomic():
        photo.delete()
        raise _Boom()
    assert RobotPhoto.objects.filter(pk=photo_pk).exists()
    assert stored.exists()


def test_storage_failure_during_cleanup_is_logged_not_raised(
    client, settings, tmp_path, django_capture_on_commit_callbacks, monkeypatch, caplog
):
    """A storage error during deferred cleanup must not surface as a
    request error — the row delete is already committed; an orphaned
    file is the benign failure mode."""
    import logging

    from django.core.files.storage import FileSystemStorage

    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    photo = RobotPhoto.objects.get(robot__team=team)

    def _boom(self, name):
        raise OSError("storage unavailable")

    monkeypatch.setattr(FileSystemStorage, "delete", _boom)
    with (
        caplog.at_level(logging.WARNING, logger="soccer.models"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        photo.delete()
    assert not RobotPhoto.objects.filter(pk=photo.pk).exists()
    assert any("Failed to delete robot photo file" in r.message for r in caplog.records)


def test_upload_accepts_photo_with_unsanitizable_filename(client, settings, tmp_path):
    """A valid image whose filename sanitizes to empty (emoji-only) must
    still upload: get_valid_filename raises SuspiciousFileOperation on such
    stems, so _jpg_name must fall back to ``robot-photo`` rather than 400."""
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    upload = _png_upload(name="\U0001f600\U0001f600\U0001f600.png")
    resp = client.post(_upload_url(league, team), {"image": upload, "caption": "front"})

    assert resp.status_code in (302, 303)
    assert RobotPhoto.objects.count() == 1
    photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
    assert photo.image.name.endswith(".jpg")


def test_corrupt_image_upload_shows_form_error(client, settings, tmp_path):
    """An upload that passes ImageField's header check but fails full
    decode in the normalizer (truncated JPEG) stores no row and surfaces a
    user-facing error message."""
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    buf = io.BytesIO()
    Image.new("RGB", (400, 400), "red").save(buf, format="JPEG", quality=95)
    full = buf.getvalue()
    truncated = full[: len(full) // 2]
    upload = SimpleUploadedFile("robot.jpg", truncated, content_type="image/jpeg")

    resp = client.post(_upload_url(league, team), {"image": upload}, follow=True)

    assert RobotPhoto.objects.count() == 0
    assert b"Upload a valid image file." in resp.content


def test_upload_composites_palette_transparency_on_white(client, settings, tmp_path):
    """A P-mode PNG with a tRNS/transparency chunk has no ``A`` band, so it
    must be promoted to RGBA before compositing; otherwise transparent
    pixels keep their palette color instead of showing the white
    background."""
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    palette = Image.new("P", (20, 20))
    # index 0 = red (marked transparent), index 1 = green (opaque)
    palette.putpalette([255, 0, 0, 0, 255, 0] + [0] * (256 * 3 - 6))
    for x in range(20):
        for y in range(20):
            palette.putpixel((x, y), 0 if x < 10 else 1)
    palette.info["transparency"] = 0
    pbuf = io.BytesIO()
    palette.save(pbuf, format="PNG")
    upload = SimpleUploadedFile("palette.png", pbuf.getvalue(), content_type="image/png")

    resp = client.post(_upload_url(league, team), {"image": upload})

    assert resp.status_code in (302, 303)
    photo = RobotPhoto.objects.get(robot=team.robots.get(number=1))
    with Image.open(tmp_path / photo.image.name) as stored:
        assert stored.format == "JPEG"
        stored.load()
        rgb = stored.convert("RGB")
        # A pixel from the transparent (index 0) left half must composite
        # to near-white, not stay red.
        transparent_pixel = rgb.getpixel((2, 2))
        assert min(transparent_pixel) > 200, transparent_pixel
