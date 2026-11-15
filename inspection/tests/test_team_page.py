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


def ask_photos(league, slots=None, *, team_photo=True):
    """The league's checklist asks for these robot photo slots (Top required, Front not) and, by
    default, a team photo."""
    checklist = ChecklistTemplate.objects.get(tournament=league.tournament)
    checklist.photo_slots = (
        [
            {"key": "top", "label": "Top", "required": True},
            {"key": "front", "label": "Front", "required": False},
        ]
        if slots is None
        else slots
    )
    checklist.team_photo = team_photo
    checklist.save()
    return checklist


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


def upload(client, team, robot=None, name="robot.png", slot=None):
    data = {"image": png(name)}
    if robot:
        data["robot"] = robot
    if slot:
        data["slot"] = slot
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


def test_soccer_team_opens_with_every_robot_side_by_side_and_no_picker(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    for url in (page_url(team), page_url(team, 2)):  # a robot in the URL does not narrow it
        page = soccer_inspector.get(url).content.decode()
        assert "Robot 1" in page and "Robot 2" in page and "Rename" in page
        assert "All robots" not in page
        assert "insp-robots-multi" in page
        assert "?robot=1&amp;new=1" in page and "?robot=2&amp;new=1" in page
    # Choosing a robot opens its form.
    assert soccer_inspector.get(page_url(team, 2, new=1)).status_code == 200


def test_each_robot_card_shows_the_status_of_every_point(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    InspectionPointFactory(league=soccer, name="Check-in", moment="once", checklist=None)
    InspectionFactory(
        robot=RobotFactory(team=team, number=1), inspection_date=tournament_today(soccer.tournament)
    )
    page = soccer_inspector.get(page_url(team)).content.decode()
    robot_one, robot_two = page.split('id="robot-2"')[0], page.split('id="robot-2"')[1]
    for card in (robot_one, robot_two):
        assert "Each morning" in card and "Check-in" in card
    assert robot_one.count('data-point-status="ok"') == 2  # a pass today counts for both points
    assert robot_two.count('data-point-status="missing"') == 2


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


def test_a_required_slot_blocks_save(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    response = soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    assert response.status_code == 400
    assert "Add the required photos first: Top." in response.content.decode()
    assert not Inspection.objects.exists()
    # A photo of the team does not count, nor one of another robot, another slot or "other".
    upload(soccer_inspector, team)
    upload(soccer_inspector, team, 2, slot="top")
    upload(soccer_inspector, team, 1, slot="front")
    upload(soccer_inspector, team, 1)
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400
    upload(soccer_inspector, team, 1, slot="top")
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    assert Inspection.objects.count() == 1


def test_a_slot_that_is_not_required_does_not_block(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer, [{"key": "top", "label": "Top", "required": False}])
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302


def test_a_required_photo_must_be_of_that_day(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    PhotoFactory(
        robot=RobotFactory(team=team, number=1), slot="top", photo_date=datetime.date(2000, 1, 1)
    )
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400


def test_the_form_flags_a_required_slot_until_it_has_a_photo_of_today(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    page = soccer_inspector.get(page_url(team, 1, new=1)).content.decode()
    assert page.count("data-slot-missing") == 1  # Top is required, Front is not
    assert 'name="slot" value="top"' in page and 'name="slot" value="front"' in page
    assert "Other photos" in page and "Team photo" in page
    upload(soccer_inspector, team, 1, slot="top")
    assert (
        "data-slot-missing" not in soccer_inspector.get(page_url(team, 1, new=1)).content.decode()
    )


def test_the_team_photo_shows_only_when_a_checklist_asks_for_it(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer, team_photo=False)
    assert "Team photo" not in soccer_inspector.get(page_url(team)).content.decode()
    assert "Team photo" not in soccer_inspector.get(page_url(team, 1, new=1)).content.decode()
    ask_photos(soccer, team_photo=True)
    assert "Team photo" in soccer_inspector.get(page_url(team)).content.decode()
    assert "Team photo" in soccer_inspector.get(page_url(team, 1, new=1)).content.decode()


def test_without_slots_the_robot_has_the_one_photo_block(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Photo of robot 1" in page and "Other photos" not in page
    assert 'name="slot"' not in page


def test_each_robot_card_has_a_block_per_slot_and_the_other_photos(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    top = PhotoFactory(robot=RobotFactory(team=team, number=2), slot="top")
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert page.count('data-slot="top"') == 2 and page.count('data-slot="front"') == 2
    assert page.count("<strong>Other photos</strong>") == 2
    robot_two = page.split('id="robot-2"')[1]
    assert f"/photos/{top.pk}/image/" in robot_two
    assert f"/photos/{top.pk}/image/" not in page.split('id="robot-2"')[0]


def test_a_slot_the_checklist_dropped_keeps_its_photos_under_other_photos(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer, [])
    old = PhotoFactory(robot=RobotFactory(team=team, number=1), slot="top")
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert f"/photos/{old.pk}/image/" in page


def test_an_upload_names_a_slot_the_checklists_ask_for(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    assert upload(soccer_inspector, team, 1, slot="top").status_code == 302
    assert Photo.objects.get().slot == "top"
    url = reverse(
        "inspection:photo_upload", kwargs={"slug": soccer.tournament.slug, "team_pk": team.pk}
    )
    bad = soccer_inspector.post(
        url,
        {"image": png(), "robot": 1, "slot": "nope"},
        headers={"X-Requested-With": "fetch"},
    )
    assert bad.status_code == 400 and bad.json()["ok"] is False
    assert Photo.objects.count() == 1
    # The team photo has no slots, whatever is posted.
    soccer_inspector.post(url, {"image": png(), "slot": "top"})
    assert Photo.objects.get(team=team).slot == "other"


def test_a_new_photo_of_a_slot_adds_and_the_newest_shows(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    upload(soccer_inspector, team, 1, slot="top")
    upload(soccer_inspector, team, 1, slot="top")
    assert Photo.objects.filter(slot="top").count() == 2


def test_a_recorded_inspection_keeps_the_photo_slots_it_was_checked_against(
    soccer_inspector, soccer, host_client
):
    team = TeamFactory(league=soccer)
    checklist = ask_photos(soccer)
    upload(soccer_inspector, team, 1, slot="top")
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    recorded = Inspection.objects.get().checklist_version
    assert [s["key"] for s in recorded.photo_slots] == ["top", "front"]
    assert recorded.team_photo is True
    ask_photos(soccer, [], team_photo=False)
    upload(soccer_inspector, team, 2)
    assert soccer_inspector.post(page_url(team), {"robot": 2, **FULL_PASS}).status_code == 302
    recorded.refresh_from_db()
    assert [s["key"] for s in recorded.photo_slots] == ["top", "front"]
    newer = checklist.versions.order_by("-number").first()
    assert newer.number == recorded.number + 1 and newer.photo_slots == []


def test_editing_the_slots_does_not_change_a_recorded_inspections_page(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    upload(soccer_inspector, team, 1, slot="top")
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    ask_photos(soccer, [{"key": "side", "label": "Side", "required": False}], team_photo=False)

    page = soccer_inspector.get(page_url(team)).content.decode()
    recorded, new = page.split('id="robot-1"')[1].split('id="robot-2"')
    assert 'data-slot="top"' in recorded and 'data-slot="front"' in recorded
    assert 'data-slot="side"' not in recorded
    assert 'data-slot="side"' in new and 'data-slot="top"' not in new  # live, nothing recorded
    assert "Team photo" in page  # the recorded inspection asked for one

    # An upload joins today's inspection and fits what that asked, not the checklist as edited.
    assert upload(soccer_inspector, team, 1, slot="front").status_code == 302
    upload(soccer_inspector, team, 1, slot="side")
    assert sorted(Photo.objects.values_list("slot", flat=True)) == ["front", "top"]
    upload(soccer_inspector, team, 2, slot="side")
    assert Photo.objects.filter(robot__number=2, slot="side").count() == 1


def test_team_photo_newest_shown(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer, [])  # the checklist wants a team photo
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


def test_non_ascii_digits_in_the_robot_or_inspection_are_a_404_not_a_500(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    assert soccer_inspector.get(page_url(team, "²")).status_code == 404
    assert soccer_inspector.get(page_url(team, 1, inspection="²")).status_code == 404
