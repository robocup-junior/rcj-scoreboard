"""Robot photos: upload normalisation, authorised serving, and storage cleanup."""

import hashlib
import io
import os
import pathlib
import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import TeamFactory
from inspection import photos
from inspection.models import ChecklistTemplate, Photo
from inspection.photos import ROBOT_PHOTO_THUMB_EDGE
from inspection.service import tournament_today
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionFactory,
    InspectionPointFactory,
    PhotoFactory,
    RobotFactory,
    gps_jpeg,
    pixels_equal,
    png,
    robot_url,
)
from inspection.tests.factories import upload as make_upload

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(media_root):
    """Every test here writes photos: keep them out of the real media folder."""


@pytest.fixture
def team(league, profile):
    checklist = ChecklistTemplate.objects.get(tournament=league.tournament)
    checklist.team_photo = True
    checklist.save()
    return TeamFactory(league=league)


def _ask_slots(team):
    checklist = ChecklistTemplate.objects.get(tournament=team.league.tournament)
    checklist.photo_slots = [
        {"key": key, "label": key.capitalize(), "required": False}
        for key in ("top", "front", "bottom")
    ]
    checklist.save()


def _url(team, name, **extra):
    kwargs = {"slug": team.league.tournament.slug, "team_pk": team.pk}
    return reverse(f"inspection:{name}", kwargs={**kwargs, **extra})


def _flashed(response) -> str:
    """The message the redirect's page will show (the client keeps the earlier ones too)."""
    return str([str(m) for m in response.wsgi_request._messages][-1])


def _post(client, team, upload=None, robot=1, follow=False, **extra):
    """Add a photo of robot ``robot``; ``robot=None`` adds a team photo."""
    data = {"image": upload or png(), **extra}
    if robot:
        data["robot"] = robot
    return client.post(_url(team, "photo_upload"), data, follow=follow)


class TestUploadAndServe:
    def test_uploads_are_normalised_stored_served_and_refused_when_bad(
        self, inspector_client, team, settings, monkeypatch, django_capture_on_commit_callbacks
    ):
        """Slow on purpose: one team and login serve every upload facet, so the photo rows
        accumulate and each step finds its own by the newest primary key."""
        newest = lambda: Photo.objects.latest("pk")  # noqa: E731

        # The stored original has no GPS and the same pixels.
        raw = gps_jpeg(orientation=6)
        upload = SimpleUploadedFile("gps.jpg", raw, content_type="image/jpeg")
        assert _post(inspector_client, team, upload).status_code == 302
        photo = newest()
        stored = pathlib.Path(photo.image.path).read_bytes()
        assert b"SecretCam" not in stored
        with Image.open(io.BytesIO(stored)) as im:
            assert not im.getexif().get_ifd(0x8825)
        assert pixels_equal(raw, stored)
        with photo.thumbnail.open("rb") as f, Image.open(f) as thumb:
            assert thumb.size == (48, 64)  # orientation 6 applied to the thumbnail

        # An original is stored unchanged, with a thumbnail.
        upload = make_upload(Image.new("RGB", (1600, 900), "red"), "front.jpg", "JPEG", quality=92)
        digest = hashlib.sha256(upload.read()).hexdigest()
        upload.seek(0)
        resp = _post(inspector_client, team, upload)
        assert resp.status_code == 302
        assert resp["Location"] == robot_url(team)
        photo = newest()
        assert photo.robot == team.robots.get(number=1) and photo.team is None
        assert photo.photo_date == tournament_today(team.league.tournament)
        with photo.image.open("rb") as stored:
            assert hashlib.sha256(stored.read()).hexdigest() == digest
        with photo.thumbnail.open("rb") as thumb_file, Image.open(thumb_file) as thumb:
            assert max(thumb.size) <= ROBOT_PHOTO_THUMB_EDGE
        assert "thumbs/" in photo.thumbnail.name
        # The thumb variant serves the thumbnail; a photo without one falls back to the original.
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

        # A team photo belongs to the team, not a robot.
        assert _post(inspector_client, team, robot=None).status_code == 302
        photo = newest()
        assert photo.team == team and photo.robot is None

        # A fetch upload answers JSON.
        resp = inspector_client.post(
            _url(team, "photo_upload"),
            {"image": png(), "robot": 1},
            headers={"X-Requested-With": "fetch"},
        )
        photo = newest()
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

        # Uploads add and never replace.
        robots, teams = (
            Photo.objects.filter(robot__isnull=False).count(),
            Photo.objects.filter(team=team).count(),
        )
        with django_capture_on_commit_callbacks(execute=True):
            _post(inspector_client, team)
            _post(inspector_client, team)
            _post(inspector_client, team, robot=None)
            _post(inspector_client, team, robot=None)
        assert Photo.objects.filter(robot__isnull=False).count() == robots + 2
        assert Photo.objects.filter(team=team).count() == teams + 2
        assert all(pathlib.Path(p.image.path).exists() for p in Photo.objects.all())

        # A photo near the form limit uploads past the request limits: the explicit limits must
        # not shrink what PhotoForm accepts; files are spooled to disk, never refused.
        noise = Image.frombytes("RGB", (1800, 1700), os.urandom(1800 * 1700 * 3))
        upload = make_upload(noise, compress_level=0)
        assert upload.size > settings.FILE_UPLOAD_MAX_MEMORY_SIZE
        assert upload.size > settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        assert upload.size < photos.ROBOT_PHOTO_MAX_BYTES
        assert _post(inspector_client, team, upload).status_code == 302

        # Bad uploads are refused and store nothing.
        stored_count = Photo.objects.count()
        filler = "x" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1)
        assert _post(inspector_client, team, filler=filler).status_code == 400
        with monkeypatch.context() as patch:
            patch.setattr(photos, "ROBOT_PHOTO_MAX_BYTES", 10)
            resp = _post(inspector_client, team)
            assert "too large" in _flashed(resp)
        junk = SimpleUploadedFile("robot.jpg", b"not an image", "image/jpeg")
        assert _post(inspector_client, team, junk).status_code == 302
        gif = make_upload(Image.new("RGB", (10, 10)), "robot.gif", "GIF")
        resp = _post(inspector_client, team, gif)
        assert "JPEG, PNG or WebP" in _flashed(resp)
        # A truncated JPEG passes the header checks but fails the full decode.
        full = make_upload(Image.new("RGB", (400, 400), "red"), fmt="JPEG").read()
        upload = SimpleUploadedFile("robot.jpg", full[: len(full) // 2], "image/jpeg")
        resp = _post(inspector_client, team, upload)
        assert "Upload a valid image file." in _flashed(resp)
        assert Photo.objects.count() == stored_count

    # clause: IN-109
    def test_photo_messages_numbers_and_the_page_show_each_photo(self, inspector_client, team):
        """Slow on purpose: one team takes the photos in turn, so the numbers carry on."""
        _ask_slots(team)
        _post(inspector_client, team, slot="top")  # photo 1
        for robot, slot, message, number in [
            (1, "", "Photo 2 saved.", 2),
            (1, "front", "Front photo saved.", 3),
            (None, "", "Team photo saved.", None),
        ]:
            extra = {"slot": slot} if slot else {}
            body = inspector_client.post(
                _url(team, "photo_upload"),
                {"image": png(), **({"robot": robot} if robot else {}), **extra},
                headers={"X-Requested-With": "fetch"},
            ).json()
            assert (body["message"], body["number"]) == (message, number)
        resp = _post(inspector_client, team)  # the message waits for the redirect's page
        assert _flashed(resp) == "Photo 4 saved."

        # Every robot photo shows its number.
        fresh = team
        page = inspector_client.get(robot_url(fresh)).content.decode()
        assert sorted(re.findall(r"data-photo-number>(\d+)<", page)) == ["1", "2", "3", "4"]
        # The page shows the newest thumbnail and older ones behind it.
        *_, older, newest = Photo.objects.filter(robot__team=fresh).order_by("pk")
        assert _url(fresh, "photo_image", photo_pk=newest.pk) + "?variant=thumb" in page
        assert page.index("data-photo-newest") < page.index("data-photo-older-box")
        assert _url(fresh, "photo_image", photo_pk=older.pk) + "?variant=thumb" in page
        assert newest.image.url not in page and older.image.url not in page
        team_photo = Photo.objects.get(team=fresh)
        assert _url(fresh, "photo_image", photo_pk=team_photo.pk) + "?variant=thumb" in page

        # The record page numbers its photos as the team page does.
        record_team = TeamFactory(league=team.league)
        robot = RobotFactory(team=record_team, number=1)
        PhotoFactory(robot=robot)  # photo 1: of no record
        inspection = InspectionFactory(robot=robot)
        PhotoFactory(robot=robot, inspection=inspection)
        PhotoFactory(robot=robot, inspection=inspection)
        page = inspector_client.get(
            robot_url(record_team, inspection=inspection.pk)
        ).content.decode()
        assert sorted(re.findall(r"data-photo-number>(\d+)<", page)) == ["2", "3"]

        # A point's form names the slot as its checklist does: two checklists may label one slot
        # key differently, and the message uses the label of the form the photo came from.
        slot_team = TeamFactory(league=team.league)
        wiring = ChecklistTemplateFactory(
            tournament=team.league.tournament,
            sport=team.league.league_type,
            photo_slots=[{"key": "front", "label": "Wiring", "required": False}],
        )
        point = InspectionPointFactory(league=team.league, checklist=wiring, name="Repairs")

        def saved():
            return inspector_client.post(
                _url(slot_team, "photo_upload"),
                {"image": png(), "robot": 1, "slot": "front", "point": point.pk},
                headers={"X-Requested-With": "fetch"},
            ).json()["message"]

        assert saved() == "Wiring photo saved."
        # Recorded there today, then relabelled: a new inspection's form shows the new label,
        # which here ends in "photo" already.
        InspectionFactory(
            robot=slot_team.robots.get(number=1),
            point=point,
            inspection_date=tournament_today(team.league.tournament),
        )
        wiring.photo_slots = [{"key": "front", "label": "Wiring harness photo", "required": False}]
        wiring.save()
        assert saved() == "Wiring harness photo saved."
        # A form loaded before the slot was removed: the recorded version still names it.
        wiring.photo_slots = []
        wiring.save()
        assert saved() == "Wiring photo saved."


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
