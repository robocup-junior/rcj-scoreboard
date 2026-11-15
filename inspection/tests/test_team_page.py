"""The team inspection page for both sports: robots, photos, the form, the history, roles."""

import datetime
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from inspection.models import ChecklistTemplate, Inspection, LeagueInspection, Photo
from inspection.nav import team_url
from inspection.service import tournament_today
from inspection.tests.factories import (
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db

FULL_PASS = {
    "crit_dimensions_ok": "true",
    "crit_ball_zone_ok": "true",
    "crit_weight_g": "1490",
    "crit_no_ir_emission": "true",
    "crit_voltage_v": "12",
    "crit_top_marker": "true",
    "crit_handle": "true",
    "crit_kicker_compliant": "yes",
    "crit_colors_ok": "true",
    "result": "pass",
    "notes": "",
}


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def soccer(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    LeagueInspectionFactory(league=league, category="infrared", robots_per_team=2)
    return league


@pytest.fixture
def rescue(tournament):
    league = LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue"
    )
    LeagueInspectionFactory(league=league, category="rescue_line", robots_per_team=1)
    return league


def require_photo(league):
    checklist = ChecklistTemplate.objects.get(tournament=league.tournament)
    checklist.requires_robot_photo = True
    checklist.save()


def grant(client, tournament, role):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    client.force_login(user)
    return client


@pytest.fixture
def soccer_inspector(client, tournament):
    return grant(client, tournament, "soccer.inspector")


def page_url(team, robot=None, **query):
    return team_url(team.league.tournament.slug, team, robot, **query)


def png(name="robot.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "navy").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def upload(client, team, robot=None, name="robot.png"):
    data = {"image": png(name)}
    if robot:
        data["robot"] = robot
    url = reverse(
        "inspection:photo_upload", kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk}
    )
    return client.post(url, data)


def test_rescue_inspector_cannot_open_soccer_team(client, tournament, soccer, rescue):
    soccer_team = TeamFactory(league=soccer)
    rescue_team = TeamFactory(league=rescue)
    grant(client, tournament, "rescue.inspector")
    assert client.get(page_url(soccer_team)).status_code == 403
    assert client.get(page_url(soccer_team, 1, new=1)).status_code == 403
    assert client.post(page_url(soccer_team), {"robot": 1, **FULL_PASS}).status_code == 403
    assert client.get(page_url(rescue_team)).status_code == 200
    assert not Inspection.objects.exists()


def test_rescue_single_robot_has_no_picker(client, tournament, rescue):
    team = TeamFactory(league=rescue)
    grant(client, tournament, "rescue.inspector")
    page = client.get(page_url(team)).content.decode()
    assert "The robot" in page
    assert "Robot 1" not in page and "Rename" not in page
    assert "?robot=1&amp;new=1" in page
    form = client.get(page_url(team, 1, new=1)).content.decode()
    assert "the robot" in form and "Robot 1" not in form


def test_soccer_team_lists_every_robot(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Robot 1" in page and "Robot 2" in page and "Rename" in page
    narrowed = soccer_inspector.get(page_url(team, 2)).content.decode()
    assert "Robot 2" in narrowed and "Robot 1" not in narrowed


def test_robot_outside_the_setup_is_404(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    assert soccer_inspector.get(page_url(team, 3)).status_code == 404
    assert soccer_inspector.get(page_url(team, 0)).status_code == 404  # no robot 0
    foreign = TeamFactory(league=LeagueFactory())  # a team of another tournament
    url = reverse("inspection:team", kwargs={"slug": soccer.tournament.slug, "team_pk": foreign.pk})
    assert soccer_inspector.get(url).status_code == 404


def test_recording_a_pass_keeps_the_photos_and_shows_in_history(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    assert upload(soccer_inspector, team, 1).status_code == 302
    response = soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    assert response.status_code == 302
    inspection = Inspection.objects.get()
    assert inspection.result == "pass" and inspection.robot.number == 1
    assert inspection.photos.count() == 1  # the photo of the day is adopted
    page = soccer_inspector.get(response["Location"]).content.decode()
    assert f"?robot=1&amp;inspection={inspection.pk}" in page


def test_a_failed_form_keeps_the_inputs(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    response = soccer_inspector.post(
        page_url(team), {"robot": 1, "crit_weight_g": "1490", "result": ""}
    )
    assert response.status_code == 400
    page = response.content.decode()
    assert 'value="1490"' in page
    assert not Inspection.objects.exists()


def test_the_form_has_the_mobile_controls(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    page = soccer_inspector.get(page_url(team, 1, new=1)).content.decode()
    assert 'inputmode="decimal"' in page
    assert "≤ 1500" in page or "≤ 1,500" in page
    assert 'capture="environment"' in page
    assert 'class="insp-pass"' in page and 'class="insp-fail"' in page
    assert "js/inspection_form.js" in page and "insp-bar" in page


def test_required_robot_photo_blocks_save(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    require_photo(soccer)
    response = soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    assert response.status_code == 400
    assert "photo of the robot" in response.content.decode()
    assert not Inspection.objects.exists()
    # A photo of the team does not count, nor one of another robot.
    upload(soccer_inspector, team)
    upload(soccer_inspector, team, 2)
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400
    upload(soccer_inspector, team, 1)
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    assert Inspection.objects.count() == 1


def test_a_required_photo_must_be_of_that_day(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    require_photo(soccer)
    PhotoFactory(robot=RobotFactory(team=team, number=1), photo_date=datetime.date(2000, 1, 1))
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400


def test_checklist_editor_sets_requires_robot_photo(host_client, soccer):
    checklist = ChecklistTemplate.objects.get(tournament=soccer.tournament)
    url = reverse(
        "inspection:checklist_edit",
        kwargs={"slug": soccer.tournament.slug, "pk": checklist.pk},
    )
    page = host_client.get(url).content.decode()
    assert (
        'name="requires_robot_photo"' in page
        and "checked" not in page.split("requires-robot")[1][:80]
    )
    body = {
        "name": checklist.name,
        "requires_robot_photo": "on",
        "items-TOTAL_FORMS": "0",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "0",
        "items-MAX_NUM_FORMS": "1000",
    }
    assert host_client.post(url, body).status_code == 302
    checklist.refresh_from_db()
    assert checklist.requires_robot_photo is True
    body.pop("requires_robot_photo")
    assert host_client.post(url, body).status_code == 302
    checklist.refresh_from_db()
    assert checklist.requires_robot_photo is False


def test_team_photo_newest_shown(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    old = PhotoFactory(robot=None, team=team)
    new = PhotoFactory(robot=None, team=team)
    old.created_at = "2026-01-01T10:00:00Z"
    old.save()
    page = soccer_inspector.get(page_url(team)).content.decode()
    newest = page.split("data-photo-newest>")[1].split("</div>")[0]
    assert f"/photos/{new.pk}/image/" in newest and f"/photos/{old.pk}/image/" not in newest
    assert f"/photos/{old.pk}/image/" in page  # older ones stay behind the newest
    # A new upload adds; it does not replace.
    assert upload(soccer_inspector, team).status_code == 302
    assert Photo.objects.filter(team=team).count() == 3


def test_robot_photo_is_of_the_robot_and_served_behind_the_gate(client, soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    upload(soccer_inspector, team, 2)
    photo = Photo.objects.get()
    assert photo.robot.number == 2 and photo.team is None
    url = reverse(
        "inspection:photo_image",
        kwargs={"slug": soccer.tournament.slug, "team_pk": team.pk, "photo_pk": photo.pk},
    )
    for query in ({}, {"variant": "thumb"}):
        served = soccer_inspector.get(url, query)
        assert served.status_code == 200
        assert b"".join(served.streaming_content)  # reading it to the end closes the file
    other = TeamFactory(league=soccer)
    elsewhere = reverse(
        "inspection:photo_image",
        kwargs={"slug": soccer.tournament.slug, "team_pk": other.pk, "photo_pk": photo.pk},
    )
    assert soccer_inspector.get(elsewhere).status_code == 404


def test_a_fetch_upload_answers_with_json(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    url = reverse(
        "inspection:photo_upload", kwargs={"slug": soccer.tournament.slug, "team_pk": team.pk}
    )
    ok = soccer_inspector.post(url, {"image": png()}, headers={"X-Requested-With": "fetch"})
    assert ok.json()["ok"] is True and "?variant=thumb" in ok.json()["thumb"]
    bad = soccer_inspector.post(
        url,
        {"image": SimpleUploadedFile("x.png", b"nope", content_type="image/png")},
        headers={"X-Requested-With": "fetch"},
    )
    assert bad.status_code == 400 and bad.json()["ok"] is False


def test_history_is_read_only_against_the_recorded_version(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    inspection = Inspection.objects.get()
    page = soccer_inspector.get(page_url(team, 1, inspection=inspection.pk)).content.decode()
    assert "Checked against" in page and "Weight (max)" in page
    assert 'method="post"' not in page.split("data-inspection-comparison")[1]
    assert soccer_inspector.get(page_url(team, 1, inspection=inspection.pk + 99)).status_code == 404


def test_conditional_keeps_its_conditions_and_the_committee_clears_them(
    client, tournament, soccer, soccer_inspector
):
    team = TeamFactory(league=soccer)
    body = {"robot": 1, "result": "conditional", "conditions": "Tape the handle"}
    assert soccer_inspector.post(page_url(team), body).status_code == 302
    inspection = Inspection.objects.get()
    assert inspection.is_open_conditional
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Tape the handle" in page and "Clear conditions" not in page
    clear = reverse("inspection:robot_clear", kwargs={"slug": tournament.slug, "team_pk": team.pk})
    assert soccer_inspector.post(clear, {"robot": 1, "clear_note": "ok"}).status_code == 403
    grant(client, tournament, "soccer.committee")
    assert "Clear conditions" in client.get(page_url(team)).content.decode()
    assert client.post(clear, {"robot": 1, "clear_note": "Taped"}).status_code == 302
    inspection.refresh_from_db()
    assert not inspection.is_open_conditional and inspection.clear_note == "Taped"


def test_rename_a_robot(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    rename = reverse(
        "inspection:robot_rename", kwargs={"slug": soccer.tournament.slug, "team_pk": team.pk}
    )
    assert soccer_inspector.post(rename, {"robot": 2, "name": "  Striker "}).status_code == 302
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Robot 2 · Striker" in page


def test_the_inspection_of_an_earlier_day_cannot_be_changed(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    day = tournament_today(soccer.tournament).isoformat()
    assert (
        soccer_inspector.post(
            page_url(team), {"robot": 1, **FULL_PASS, "date": "2000-01-01"}
        ).status_code
        == 403
    )
    assert not Inspection.objects.exists()
    assert day


def test_archived_tournament_refuses_writes_but_shows_the_page(client, tournament, soccer):
    team = TeamFactory(league=soccer)
    inspector = grant(client, tournament, "soccer.inspector")
    InspectionFactory(robot=RobotFactory(team=team, number=1))
    PhotoFactory(robot=None, team=team)
    tournament.is_archived = True
    tournament.save()
    assert inspector.get(page_url(team)).status_code == 200
    assert inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 423
    assert upload(inspector, team, 1).status_code == 423


def test_a_league_without_points_has_no_team_page(client, tournament):
    league = LeagueFactory(tournament=tournament)
    LeagueInspection.objects.create(league=league, robots_per_team=1)
    InspectionPointFactory(league=league)
    team = TeamFactory(league=LeagueFactory(tournament=tournament, abbrev="NO"))
    grant(client, tournament, "soccer.inspector")
    assert client.get(page_url(team)).status_code == 404


def test_a_rescue_inspector_sees_no_soccer_modules_tab(client, tournament, soccer, rescue):
    grant(client, tournament, "rescue.inspector")
    response = client.get(reverse("inspection:hub", kwargs={"slug": tournament.slug}))
    assert [tab["label"] for tab in response.context["tabs"]] == ["Inspections"]


def test_the_inspections_tab_links_every_sport_to_the_team_page(
    host_client, tournament, soccer, rescue
):
    soccer_team = TeamFactory(league=soccer)
    rescue_team = TeamFactory(league=rescue)
    page = host_client.get(
        reverse("inspection:hub", kwargs={"slug": tournament.slug})
    ).content.decode()
    for team, robots in ((soccer_team, (1, 2)), (rescue_team, (1,))):
        for number in robots:
            assert f"/inspection/teams/{team.pk}/?robot={number}" in page
