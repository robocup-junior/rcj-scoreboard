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
from soccer.models import RobotPhoto
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _png_upload():
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile("robot.png", buf.read(), content_type="image/png")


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
