"""The team inspection page for both sports: robots, photos, the form, the history, roles."""

import datetime
import io
import re
import threading
import zoneinfo
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import ChecklistTemplate, Inspection, InspectionCondition, Photo
from inspection.nav import team_url
from inspection.service import tournament_today
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
    staff_client,
)

pytestmark = pytest.mark.django_db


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


@pytest.fixture
def soccer_inspector(client, tournament):
    return staff_client(client, tournament, "soccer.inspector")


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


def test_rescue_inspector_sees_only_rescue_and_a_single_robot_has_no_picker(
    client, tournament, soccer, rescue, host
):
    """Slow on purpose: one world with both sports, the role gate, the one-robot page and the hub
    links share it."""
    soccer_team = TeamFactory(league=soccer)
    rescue_team = TeamFactory(league=rescue)
    staff_client(client, tournament, "rescue.inspector")
    assert client.get(page_url(soccer_team)).status_code == 403
    assert client.get(page_url(soccer_team, 1, new=1)).status_code == 403
    assert client.post(page_url(soccer_team), {"robot": 1, **FULL_PASS}).status_code == 403
    assert not Inspection.objects.exists()
    page = client.get(page_url(rescue_team)).content.decode()
    assert "The robot" in page
    assert "Robot 1" not in page and "Rename" not in page
    assert "?robot=1&amp;new=1" in page
    form = client.get(page_url(rescue_team, 1, new=1)).content.decode()
    assert "the robot" in form and "Robot 1" not in form

    client.force_login(host)
    hub = client.get(reverse("inspection:hub", kwargs={"slug": tournament.slug})).content.decode()
    for team, robots in ((soccer_team, (1, 2)), (rescue_team, (1,))):
        for number in robots:
            assert f"/inspection/teams/{team.pk}/?robot={number}" in hub, "hub links the team page"


def test_soccer_team_page_shows_every_robot_and_refuses_bad_urls(soccer_inspector, soccer):
    """Slow on purpose: one team and login serve the layout, point statuses, URL errors and the
    failed-form facets."""
    team = TeamFactory(league=soccer)
    for url in (page_url(team), page_url(team, 2)):  # a robot in the URL does not narrow it
        page = soccer_inspector.get(url).content.decode()
        assert "Robot 1" in page and "Robot 2" in page and "Rename" in page
        assert "All robots" not in page
        assert "insp-robots-multi" in page
        assert "?robot=1&amp;new=1" in page and "?robot=2&amp;new=1" in page
        assert "Photo of robot 1" in page and "Other photos" not in page  # no slots: one block
        assert 'name="slot"' not in page
    assert soccer_inspector.get(page_url(team, 2, new=1)).status_code == 200

    # A failed form keeps the inputs.
    response = soccer_inspector.post(
        page_url(team), {"robot": 1, "crit_weight_g": "1490", "result": ""}
    )
    assert response.status_code == 400
    assert 'value="1490"' in response.content.decode()
    assert not Inspection.objects.exists()

    # Statuses per point.
    check_in = InspectionPointFactory(league=soccer, name="Check-in", moment="once")
    InspectionFactory(
        robot=team.robots.get(number=1),  # the page minted it
        point=check_in,
        inspection_date=tournament_today(soccer.tournament),
    )
    page = soccer_inspector.get(page_url(team)).content.decode()
    robot_one, robot_two = page.split('id="robot-2"')[0], page.split('id="robot-2"')[1]
    for card in (robot_one, robot_two):
        assert "Each morning" in card and "Check-in" in card
    # A pass at Check-in counts for Check-in only: the morning point is still missing.
    assert robot_one.count('data-point-status="ok"') == 1
    assert robot_one.count('data-point-status="missing"') == 1
    assert robot_two.count('data-point-status="missing"') == 2

    # URLs that name nothing.
    assert soccer_inspector.get(page_url(team, 3)).status_code == 404
    assert soccer_inspector.get(page_url(team, 0)).status_code == 404  # no robot 0
    foreign = TeamFactory(league=LeagueFactory())  # a team of another tournament
    url = reverse("inspection:team", kwargs={"slug": soccer.tournament.slug, "team_pk": foreign.pk})
    assert soccer_inspector.get(url).status_code == 404
    assert soccer_inspector.get(page_url(team, "²")).status_code == 404  # not a 500
    assert soccer_inspector.get(page_url(team, 1, inspection="²")).status_code == 404


def test_photo_slots_shape_the_form_the_uploads_and_the_save(soccer_inspector, soccer):
    """Slow on purpose: the checklist's photo asks change step by step on one team, so each facet
    builds on the one before."""
    team = TeamFactory(league=soccer)
    url = reverse(
        "inspection:photo_upload", kwargs={"slug": soccer.tournament.slug, "team_pk": team.pk}
    )

    # The team photo shows only when a checklist asks for it.
    ask_photos(soccer, team_photo=False)
    for page in (page_url(team), page_url(team, 1, new=1)):
        assert "Team photo" not in soccer_inspector.get(page).content.decode(), "team photo off"
    ask_photos(soccer)
    for page in (page_url(team), page_url(team, 1, new=1)):
        assert "Team photo" in soccer_inspector.get(page).content.decode(), "team photo on"

    # The form flags a required slot until it has a photo of today.
    form = soccer_inspector.get(page_url(team, 1, new=1)).content.decode()
    assert form.count("data-slot-missing") == 1  # Top is required, Front is not
    assert 'name="slot" value="top"' in form and 'name="slot" value="front"' in form
    assert "Other photos" in form

    # An upload names a slot the checklist asks for.
    assert upload(soccer_inspector, team, 2, slot="top").status_code == 302
    top = Photo.objects.get()
    assert top.slot == "top"
    bad = soccer_inspector.post(
        url,
        {"image": png(), "robot": 1, "slot": "nope"},
        headers={"X-Requested-With": "fetch"},
    )
    assert bad.status_code == 400 and bad.json()["ok"] is False
    assert Photo.objects.count() == 1
    soccer_inspector.post(url, {"image": png(), "slot": "top"})  # the team photo has no slots
    team_photo = Photo.objects.get(team=team)
    assert team_photo.slot == "other"

    # A photo shows in the card of its own robot only.
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert f"/photos/{top.pk}/image/" in page.split('id="robot-2"')[1]
    assert f"/photos/{top.pk}/image/" not in page.split('id="robot-2"')[0]

    # A slot the checklist dropped keeps its photos under other photos; the newest team photo
    # leads, older ones stay behind it.
    ask_photos(soccer, [])
    newest = PhotoFactory(robot=None, team=team)
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert f"/photos/{top.pk}/image/" in page
    lead = page.split("data-photo-newest>")[1].split("</div>")[0]
    assert f"/photos/{newest.pk}/image/" in lead and f"/photos/{team_photo.pk}/image/" not in lead
    assert f"/photos/{team_photo.pk}/image/" in page

    # A required slot blocks the save; a photo of the team, another robot, another slot or "other"
    # does not fill it.
    ask_photos(soccer)
    response = soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    assert response.status_code == 400
    assert "Add the required photos first: Top." in response.content.decode()
    assert not Inspection.objects.exists()
    upload(soccer_inspector, team, 1, slot="front")
    upload(soccer_inspector, team, 1)
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400
    upload(soccer_inspector, team, 1, slot="top")
    form = soccer_inspector.get(page_url(team, 1, new=1)).content.decode()
    assert "data-slot-missing" not in form, "the form no longer flags Top"
    response = soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    assert response.status_code == 302
    inspection = Inspection.objects.get()
    assert inspection.result == "pass" and inspection.robot.number == 1
    assert inspection.photos.filter(slot="top").exists()  # the photo of the day is adopted
    page = soccer_inspector.get(response["Location"]).content.decode()
    assert f"?robot=1&amp;inspection={inspection.pk}" in page

    # History is read-only against the recorded version.
    page = soccer_inspector.get(page_url(team, 1, inspection=inspection.pk)).content.decode()
    assert "Checked against" in page and "Weight (max)" in page
    assert 'method="post"' not in page.split("data-inspection-comparison")[1]
    assert soccer_inspector.get(page_url(team, 1, inspection=inspection.pk + 99)).status_code == 404

    # A slot that is not required does not block.
    ask_photos(soccer, [{"key": "side", "label": "Side", "required": False}])
    assert soccer_inspector.post(page_url(team), {"robot": 2, **FULL_PASS}).status_code == 302


def test_a_record_keeps_the_checklist_it_was_checked_against(soccer_inspector, soccer):
    """Slow on purpose: one recorded inspection is checked against several later edits of the
    photo slots."""
    team = TeamFactory(league=soccer)
    checklist = ask_photos(soccer)
    upload(soccer_inspector, team, 1, slot="top")
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    recorded = Inspection.objects.get(robot__number=1)
    first_version = recorded.checklist_version
    assert [s["key"] for s in first_version.photo_slots] == ["top", "front"]
    assert first_version.team_photo is True

    ask_photos(soccer, [{"key": "side", "label": "Side", "required": False}], team_photo=False)
    page = soccer_inspector.get(page_url(team)).content.decode()
    recorded_card, new_card = page.split('id="robot-1"')[1].split('id="robot-2"')
    assert 'data-slot="top"' in recorded_card and 'data-slot="front"' in recorded_card
    assert 'data-slot="side"' not in recorded_card
    assert 'data-slot="side"' in new_card and 'data-slot="top"' not in new_card  # live
    assert "Team photo" in page  # the recorded inspection asked for one

    # An upload joins today's inspection when that asked for its slot; a slot of the checklist
    # as edited waits, unlinked, for a new inspection.
    assert upload(soccer_inspector, team, 1, slot="front").status_code == 302
    upload(soccer_inspector, team, 1, slot="side")
    linked = Photo.objects.filter(robot__number=1, inspection__isnull=False)
    assert sorted(linked.values_list("slot", flat=True)) == ["front", "top"]
    assert Photo.objects.get(robot__number=1, slot="side").inspection is None
    upload(soccer_inspector, team, 2, slot="side")
    assert Photo.objects.filter(robot__number=2, slot="side").count() == 1

    # A required slot added after the record can be filled the same day; its photo joins the new
    # inspection, which re-records the day's.
    ask_photos(soccer, [{"key": "rear", "label": "Rear", "required": True}], team_photo=False)
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400
    assert upload(soccer_inspector, team, 1, slot="rear").status_code == 302
    rear = Photo.objects.get(slot="rear")
    assert rear.inspection is None  # not part of what the recorded inspection asked
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    rear.refresh_from_db()
    assert rear.inspection_id == recorded.pk  # the same-day record, re-recorded
    recorded.refresh_from_db()
    assert [s["key"] for s in recorded.checklist_version.photo_slots] == ["rear"]
    first_version.refresh_from_db()
    assert [s["key"] for s in first_version.photo_slots] == ["top", "front"]
    newest = checklist.versions.order_by("-number").first()
    assert newest.number > first_version.number and newest.pk == recorded.checklist_version_id


def test_conditions_are_kept_replaced_and_cleared_by_the_committee(
    client, tournament, soccer, soccer_inspector
):
    """Slow on purpose: one league serves both condition flows, on two teams."""
    team = TeamFactory(league=soccer)
    body = {"robot": 1, "result": "conditional", "conditions": "Tape the handle"}
    assert soccer_inspector.post(page_url(team), body).status_code == 302
    inspection = Inspection.objects.get()
    assert inspection.is_open_conditional
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Tape the handle" in page and "Clear conditions" not in page
    clear = reverse("inspection:robot_clear", kwargs={"slug": tournament.slug, "team_pk": team.pk})
    assert soccer_inspector.post(clear, {"robot": 1, "clear_note": "ok"}).status_code == 403
    staff_client(client, tournament, "soccer.committee")
    assert "Clear conditions" in client.get(page_url(team)).content.decode()
    assert client.post(clear, {"robot": 1, "clear_note": "Taped"}).status_code == 302
    inspection.refresh_from_db()
    assert not inspection.is_open_conditional and inspection.clear_note == "Taped"
    # IN-088: the history and the saved record say Cleared, not Pass.
    history = client.get(page_url(team, 1)).content.decode()
    assert re.findall(r'data-history-result="(\w+)"', history) == ["cleared"]
    record = client.get(page_url(team, 1, inspection=inspection.pk)).content.decode()
    assert re.findall(r'data-record-result="(\w+)"', record) == ["cleared"]

    # clause: IN-092
    staff_client(client, tournament, "soccer.inspector")
    team = TeamFactory(league=soccer)
    robot = RobotFactory(team=team, number=1)
    yesterday = tournament_today(soccer.tournament) - datetime.timedelta(days=1)
    earlier = InspectionFactory(robot=robot, inspection_date=yesterday, result="conditional")
    kicker = earlier.conditions.create(text="Shorten the kicker", met_at=timezone.now())
    body = {"robot": 1, **FULL_PASS, "result": "conditional"}
    assert client.post(page_url(team), {**body, "conditions": "Tape the handle"}).status_code == 302
    assert client.post(page_url(team), {**body, "conditions": "Re-weigh"}).status_code == 302
    tape = InspectionCondition.objects.get(text="Tape the handle", inspection__robot__team=team)
    page = client.get(page_url(team, 1)).content.decode()
    past = dict(re.findall(r'data-past-condition="(\d+)" data-state="(\w+)"', page))
    # The open "Re-weigh" stays under Open conditions, not among the past ones.
    assert past == {str(tape.pk): "replaced", str(kicker.pk): "met"}


def test_a_league_without_points_has_no_team_page(client, tournament):
    league = LeagueFactory(tournament=tournament)
    LeagueInspectionFactory(league=league, robots_per_team=1, mode=None)
    InspectionPointFactory(league=league)
    team = TeamFactory(league=LeagueFactory(tournament=tournament, abbrev="NO"))
    staff_client(client, tournament, "soccer.inspector")
    assert client.get(page_url(team)).status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs two real connections")
def test_two_saves_of_the_same_robot_and_day_at_once_make_one_inspection(tournament, soccer):
    team = TeamFactory(league=soccer)
    RobotFactory(team=team, number=1)
    url = page_url(team)
    clients = [staff_client(Client(), tournament, "soccer.inspector") for _ in range(2)]
    barrier = threading.Barrier(2)

    def submit(client):
        try:
            barrier.wait(timeout=10)
            return client.post(url, {"robot": 1, **FULL_PASS}).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        statuses = list(pool.map(submit, clients))
    assert statuses == [302, 302]  # the second save updates the first: no error page
    assert Inspection.objects.count() == 1


def test_the_day_rolls_over_at_the_tournaments_own_midnight(soccer_inspector, soccer):
    """Honolulu is UTC-10: 23:59 there is already tomorrow in UTC, so a page that went by the UTC
    date would file the evening's save under the wrong day."""
    ask_photos(soccer, [{"key": "top", "label": "Top", "required": True}], team_photo=False)
    tournament = soccer.tournament
    tournament.timezone = "Pacific/Honolulu"
    tournament.save(update_fields=["timezone"])
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    evening_day = timezone.now().astimezone(tz).date()
    next_day = evening_day + datetime.timedelta(days=1)
    midnight = datetime.datetime.combine(next_day, datetime.time.min, tzinfo=tz)
    before = (midnight - datetime.timedelta(minutes=1)).astimezone(datetime.UTC)
    after = (midnight + datetime.timedelta(minutes=1)).astimezone(datetime.UTC)
    assert before.date() == next_day  # UTC is a day ahead of the page
    team = TeamFactory(league=soccer)
    save = {"robot": 1, **FULL_PASS}

    with mock.patch("inspection.service.timezone.now", return_value=before):
        assert upload(soccer_inspector, team, 1, slot="top").status_code == 302
        assert soccer_inspector.post(page_url(team), save).status_code == 302
        evening = Inspection.objects.get()
        assert evening.inspection_date == evening_day

    with mock.patch("inspection.service.timezone.now", return_value=after):
        # The evening's photo is not a photo of the new day.
        assert soccer_inspector.post(page_url(team), save).status_code == 400
        assert upload(soccer_inspector, team, 1, slot="top").status_code == 302
        # The evening's inspection is history now: it cannot be saved again, the new day can.
        stale = {**save, "date": evening_day.isoformat()}
        assert soccer_inspector.post(page_url(team), stale).status_code == 403
        assert soccer_inspector.post(page_url(team), save).status_code == 302
    assert sorted(Inspection.objects.values_list("inspection_date", flat=True)) == [
        evening_day,
        next_day,
    ]


@pytest.fixture
def before_each(tournament):
    """A soccer league inspected only before each match, with a match two hours away."""
    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    league = LeagueFactory(tournament=tournament, abbrev="BE", name="Before each")
    LeagueInspectionFactory(league=league, mode="every_game", robots_per_team=1)
    stage = StageFactory(league=league, name="Round 1", stage_type="round_robin")
    match = MatchFactory(stage=stage, scheduled_start=timezone.now() + datetime.timedelta(hours=2))
    return match


def test_a_before_each_league_records_inspections_for_the_next_match(soccer_inspector, before_each):
    """Slow on purpose: one match world serves the record, the foreign key, the pre-match photo
    and the no-next-match page."""
    from core.tests.factories import StageFactory
    from soccer.inspection_gate import KIND
    from soccer.tests.factories import MatchFactory

    match, team = before_each, before_each.home_team
    key = f"match:{match.pk}"
    new = f"?robot=1&amp;new=1&amp;occasion=match%3A{match.pk}"
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert new in page  # "Inspect for this match" names the occasion
    assert 'data-robot-status="missing"' in page

    # Without an occasion nothing is recorded: the form is the next match's, a POST is refused.
    response = soccer_inspector.get(page_url(team, 1, new=1))
    assert response.status_code == 302 and response["Location"].endswith(
        f"occasion=match%3A{match.pk}"
    )
    response = soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS})
    assert response.status_code == 302 and not Inspection.objects.exists()

    # Another tournament's match key shows none of its teams.
    stage = StageFactory()
    assert stage.league.tournament != match.stage.league.tournament
    foreign = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Foreign Home"),
        away_team=TeamFactory(league=stage.league, name="Foreign Away"),
    )
    response = soccer_inspector.post(
        page_url(team), {"robot": 1, "occasion": f"match:{foreign.pk}", **FULL_PASS}
    )
    assert response.status_code == 400 and not Inspection.objects.exists()
    page = response.content.decode()
    assert "Foreign Home" not in page and "Foreign Away" not in page
    assert "Before ." not in page

    # A photo taken on the next match's form is that inspection's, not an earlier record's.
    earlier = InspectionFactory(
        robot=team.robots.get(number=1),  # the pages minted it
        occasion="match:0",
        inspection_date=tournament_today(team.league.tournament),
    )
    upload_url = reverse(
        "inspection:photo_upload", kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk}
    )
    form = soccer_inspector.get(page_url(team, 1, new=1, occasion=key)).content.decode()
    assert 'name="occasion"' in form.split("data-photo-upload")[1].split("</form>")[0]
    soccer_inspector.post(upload_url, {"image": png(), "robot": 1, "occasion": key})
    photo = Photo.objects.get()
    assert photo.inspection is None

    response = soccer_inspector.post(page_url(team), {"robot": 1, "occasion": key, **FULL_PASS})
    assert response.status_code == 302
    recorded = Inspection.objects.get(occasion=key)
    photo.refresh_from_db()
    assert photo.inspection == recorded != earlier
    blocked_sides = {block.side for block in KIND.block(match) if block.blocked}
    assert blocked_sides == {"away"}  # the home team is cleared for that match, the away not
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert 'data-robot-status="ok"' in page and "Passed" in page
    assert "Inspect before the next match" not in page

    # With no next match only an extra inspection is offered.
    match.status = match.Status.CANCELLED
    match.save()
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Inspect for this match" not in page
    assert f"occasion=match%3A{match.pk}" not in page
    assert ">Extra inspection</a>" in page
    before = Inspection.objects.count()
    response = soccer_inspector.get(page_url(team, 1, new=1), follow=True)
    assert response.status_code == 200 and Inspection.objects.count() == before
    assert "no upcoming match" in response.content.decode().lower()
