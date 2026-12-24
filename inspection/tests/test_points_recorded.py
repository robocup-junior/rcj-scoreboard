"""Inspections are recorded at their own point (ruling 29, #544): a league with a once and a daily
point records both with their own checklists, the Inspections tab has a row per team and point,
and the gate asks only for the point that is missing."""

import datetime

import pytest
from django.utils import timezone

from core.models import tournament_tz
from core.tests.factories import LeagueFactory, TeamFactory
from inspection import status
from inspection.models import ChecklistItem, Inspection, InspectionPoint
from inspection.nav import team_url
from inspection.rules import Need, day_clearances
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
    staff_client,
)
from tests.facets import run_facets

pytestmark = pytest.mark.django_db


def _checklist(tournament, name, key):
    checklist = ChecklistTemplateFactory(tournament=tournament, name=name, sport="soccer")
    ChecklistItem.objects.create(checklist=checklist, key=key, label=key, kind="bool", position=0)
    return checklist


@pytest.fixture
def world(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    once = InspectionPoint.objects.create(
        league=league,
        name="Check-in",
        moment="once",
        checklist=_checklist(tournament, "Check-in list", "weight_ok"),
    )
    daily = InspectionPoint.objects.create(
        league=league,
        name="Each morning",
        moment="daily",
        checklist=_checklist(tournament, "Morning list", "battery_ok"),
        order=1,
    )
    team = TeamFactory(league=league, name="Robo")
    robot = RobotFactory(team=team, number=1)
    return league, team, robot, once, daily


def _post(client, team, point, key):
    return client.post(
        team_url(team.league.tournament.slug, team),
        {"robot": 1, "occasion": "", "point": point.pk, key: "true", "result": "pass"},
    )


def _a_once_and_a_daily_point_record_separately_with_their_own_checklists(
    client, tournament, world
):
    _league, team, robot, once, daily = world
    inspector = staff_client(client, tournament, "soccer.inspector")
    page = inspector.get(team_url(tournament.slug, team, 1)).content.decode()
    for point in (once, daily):  # one button per point
        assert f"new=1&amp;point={point.pk}" in page

    form = inspector.get(team_url(tournament.slug, team, 1, new=1, point=daily.pk))
    assert list(form.context["form"].fields) >= ["crit_battery_ok"]
    assert "crit_weight_ok" not in form.context["form"].fields

    assert _post(inspector, team, once, "crit_weight_ok").status_code == 302
    assert _post(inspector, team, daily, "crit_battery_ok").status_code == 302
    assert (
        _post(inspector, team, daily, "crit_battery_ok").status_code == 302
    )  # same point, same day

    records = {i.point_id: i for i in Inspection.objects.filter(robot=robot)}
    assert set(records) == {once.pk, daily.pk}
    assert records[once.pk].checklist_version.checklist == once.checklist
    assert records[daily.pk].checklist_version.checklist == daily.checklist
    assert {r.criterion_key for r in records[once.pk].results.all()} == {"weight_ok"}
    assert {r.criterion_key for r in records[daily.pk].results.all()} == {"battery_ok"}


def _with_several_points_the_form_needs_the_point_chosen(client, tournament, world):
    _league, team, _robot, _once, _daily = world
    inspector = staff_client(client, tournament, "soccer.inspector")
    no_point = inspector.get(team_url(tournament.slug, team, 1, new=1))
    assert no_point.status_code == 302 and "new=1" not in no_point["Location"]
    wrong = inspector.get(team_url(tournament.slug, team, 1, new=1, point="x"))
    assert wrong.status_code == 302
    refused = inspector.post(
        team_url(tournament.slug, team), {"robot": 1, "occasion": "", "result": "pass"}
    )
    assert refused.status_code == 302 and not Inspection.objects.exists()


@pytest.mark.sweep
def test_a_league_with_one_standing_point_needs_no_choice(client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry")
    LeagueInspectionFactory(league=league, mode="once", robots_per_team=1)
    team = TeamFactory(league=league)
    RobotFactory(team=team, number=1)
    inspector = staff_client(client, tournament, "soccer.inspector")
    assert inspector.get(team_url(tournament.slug, team, 1, new=1)).status_code == 200


def _the_tab_has_a_row_per_team_and_point_with_the_points_name(tournament, world):
    league, _team, robot, once, _daily = world
    now = timezone.now()
    day = now.astimezone(tournament_tz(tournament)).date()
    InspectionFactory(robot=robot, point=once, inspection_date=day)
    rows = status.rows(tournament, [league], now=now)
    assert [(r.team.name, r.point.name, r.status) for r in rows] == [
        ("Robo", "Check-in", "ok"),
        ("Robo", "Each morning", "missing"),
    ]
    assert [r.team.name for r in status.select(rows, due=True)] == ["Robo"]
    assert [r.point.name for r in status.select(rows, due=True)] == ["Each morning"]
    assert [r.point.name for r in status.select(rows, status="passed")] == ["Check-in"]


def _inspecting_again_the_same_day_is_the_latest_inspection(client, tournament, world):
    """The second inspection of a point and day reuses the first one's row, older than the other
    point's: its open Conditional still blocks, and its Pass still replaces an open Conditional."""
    league, team, _robot, once, daily = world
    inspector = staff_client(client, tournament, "soccer.inspector")
    day = datetime.datetime.now(tournament_tz(tournament)).date()

    def record(point, key, **answers):
        data = {"robot": 1, "occasion": "", "point": point.pk, key: "true", **answers}
        assert inspector.post(team_url(tournament.slug, team), data).status_code == 302
        robot = day_clearances([team], league.inspection_setup, day)[team.pk].robots[0]
        hub = [row.status for row in status.rows(tournament, [league])]
        return robot.needs, [c.text for c in robot.open_conditions], hub

    record(once, "crit_weight_ok", result="pass")
    assert record(daily, "crit_battery_ok", result="pass") == ((), [], ["ok", "ok"])
    blocked = record(once, "crit_weight_ok", result="conditional", conditions="Tape it")
    assert blocked == ((Need.CONDITIONS,), ["Tape it"], ["conditional", "conditional"])
    record(daily, "crit_battery_ok", result="conditional", conditions="Charge it")
    assert record(once, "crit_weight_ok", result="pass") == ((), [], ["ok", "ok"])


def _the_gate_blocks_only_for_the_missing_point(tournament, world):
    league, team, robot, once, daily = world
    day = datetime.datetime.now(tournament_tz(tournament)).date()

    def needs():
        clearance = day_clearances([team], league.inspection_setup, day)[team.pk]
        return clearance.robots[0].needs, clearance.can_play

    assert needs() == ((Need.INSPECTION, Need.INSPECTION_TODAY), False)
    InspectionFactory(robot=robot, point=once, inspection_date=day)
    assert needs() == ((Need.INSPECTION_TODAY,), False)
    InspectionFactory(robot=robot, point=daily, inspection_date=day)
    assert needs() == ((), True)
    Inspection.objects.filter(point=once).delete()
    assert needs() == ((Need.INSPECTION,), False)


def _a_photo_taken_for_a_point_joins_that_points_inspection(world, client, settings, tmp_path):
    """With one point recorded today, a photo taken on another point's form is that point's,
    not the recorded one's."""
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.urls import reverse
    from PIL import Image

    from inspection.models import Photo

    settings.MEDIA_ROOT = tmp_path
    league, team, _robot, once, daily = world
    inspector = staff_client(client, league.tournament, "soccer.inspector")
    assert _post(inspector, team, once, "crit_weight_ok").status_code == 302
    form = inspector.get(team_url(league.tournament.slug, team, 1, new=1, point=daily.pk))
    upload_form = form.content.decode().split("data-photo-upload")[1].split("</form>")[0]
    assert f'name="point" value="{daily.pk}"' in upload_form
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "navy").save(buffer, format="PNG")
    image = SimpleUploadedFile("robot.png", buffer.getvalue(), content_type="image/png")
    url = reverse(
        "inspection:photo_upload", kwargs={"slug": league.tournament.slug, "team_pk": team.pk}
    )
    inspector.post(url, {"image": image, "robot": 1, "point": daily.pk})
    photo = Photo.objects.get()
    assert photo.inspection is None
    assert _post(inspector, team, daily, "crit_battery_ok").status_code == 302
    photo.refresh_from_db()
    assert photo.inspection == Inspection.objects.get(point=daily)


def test_the_points_of_a_league_record_separately(client, tournament, world, settings, tmp_path):
    """Slow on purpose: the league with two points and their checklists is the cost, so every
    scenario shares it, each rolled back after."""
    run_facets(
        locals(),
        _a_once_and_a_daily_point_record_separately_with_their_own_checklists,
        _with_several_points_the_form_needs_the_point_chosen,
        _the_tab_has_a_row_per_team_and_point_with_the_points_name,
        _inspecting_again_the_same_day_is_the_latest_inspection,
        _the_gate_blocks_only_for_the_missing_point,
        _a_photo_taken_for_a_point_joins_that_points_inspection,
    )
