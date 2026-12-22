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


def test_rescue_inspector_cannot_open_soccer_team(client, tournament, soccer, rescue):
    soccer_team = TeamFactory(league=soccer)
    rescue_team = TeamFactory(league=rescue)
    staff_client(client, tournament, "rescue.inspector")
    assert client.get(page_url(soccer_team)).status_code == 403
    assert client.get(page_url(soccer_team, 1, new=1)).status_code == 403
    assert client.post(page_url(soccer_team), {"robot": 1, **FULL_PASS}).status_code == 403
    assert client.get(page_url(rescue_team)).status_code == 200
    assert not Inspection.objects.exists()


def test_rescue_single_robot_has_no_picker(client, tournament, rescue):
    team = TeamFactory(league=rescue)
    staff_client(client, tournament, "rescue.inspector")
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
    check_in = InspectionPointFactory(league=soccer, name="Check-in", moment="once")
    InspectionFactory(
        robot=RobotFactory(team=team, number=1),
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


def test_a_photo_shows_in_the_card_of_its_own_robot_only(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    top = PhotoFactory(robot=RobotFactory(team=team, number=2), slot="top")
    page = soccer_inspector.get(page_url(team)).content.decode()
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

    # An upload joins today's inspection when that asked for its slot; a slot of the checklist
    # as edited waits, unlinked, for a new inspection.
    assert upload(soccer_inspector, team, 1, slot="front").status_code == 302
    upload(soccer_inspector, team, 1, slot="side")
    linked = Photo.objects.filter(robot__number=1, inspection__isnull=False)
    assert sorted(linked.values_list("slot", flat=True)) == ["front", "top"]
    assert Photo.objects.get(robot__number=1, slot="side").inspection is None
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
def test_past_conditions_list_earlier_and_same_day_replaced_conditions(soccer_inspector, soccer):
    team = TeamFactory(league=soccer)
    robot = RobotFactory(team=team, number=1)
    yesterday = tournament_today(soccer.tournament) - datetime.timedelta(days=1)
    earlier = InspectionFactory(robot=robot, inspection_date=yesterday, result="conditional")
    kicker = earlier.conditions.create(text="Shorten the kicker", met_at=timezone.now())
    body = {"robot": 1, **FULL_PASS, "result": "conditional"}
    assert (
        soccer_inspector.post(page_url(team), {**body, "conditions": "Tape the handle"}).status_code
        == 302
    )
    assert (
        soccer_inspector.post(page_url(team), {**body, "conditions": "Re-weigh"}).status_code == 302
    )
    tape = InspectionCondition.objects.get(text="Tape the handle")
    page = soccer_inspector.get(page_url(team, 1)).content.decode()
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


def test_a_before_each_league_records_new_inspections_for_the_next_match(
    soccer_inspector, before_each
):
    from soccer.inspection_gate import KIND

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

    response = soccer_inspector.post(page_url(team), {"robot": 1, "occasion": key, **FULL_PASS})
    assert response.status_code == 302
    assert Inspection.objects.get().occasion == key
    blocked_sides = {block.side for block in KIND.block(match) if block.blocked}
    assert blocked_sides == {"away"}  # the home team is cleared for that match, the away not
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert 'data-robot-status="ok"' in page and "Passed" in page
    assert "Inspect before the next match" not in page


def test_another_tournaments_match_key_shows_none_of_its_teams(soccer_inspector, before_each):
    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    stage = StageFactory()  # of another tournament
    assert stage.league.tournament != before_each.stage.league.tournament
    foreign = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league, name="Foreign Home"),
        away_team=TeamFactory(league=stage.league, name="Foreign Away"),
    )

    response = soccer_inspector.post(
        page_url(before_each.home_team),
        {"robot": 1, "occasion": f"match:{foreign.pk}", **FULL_PASS},
    )

    assert response.status_code == 400 and not Inspection.objects.exists()
    page = response.content.decode()
    assert "Foreign Home" not in page and "Foreign Away" not in page
    assert "Before ." not in page


def test_a_before_each_league_with_no_next_match_offers_only_an_extra_inspection(
    soccer_inspector, before_each
):
    team = before_each.home_team
    before_each.status = before_each.Status.CANCELLED
    before_each.save()
    page = soccer_inspector.get(page_url(team)).content.decode()
    assert "Inspect for this match" not in page
    assert f"occasion=match%3A{before_each.pk}" not in page
    assert ">Extra inspection</a>" in page
    response = soccer_inspector.get(page_url(team, 1, new=1), follow=True)
    assert response.status_code == 200 and not Inspection.objects.exists()
    assert "no upcoming match" in response.content.decode().lower()


def test_a_required_slot_added_after_a_record_can_be_filled_on_the_same_day(
    soccer_inspector, soccer
):
    """A new inspection the same day asks for the checklist as edited; its new required slot
    takes an upload, which joins the new inspection rather than the recorded one."""
    team = TeamFactory(league=soccer)
    ask_photos(soccer)
    upload(soccer_inspector, team, 1, slot="top")
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    recorded = Inspection.objects.get(robot__number=1)
    ask_photos(soccer, [{"key": "side", "label": "Side", "required": True}], team_photo=False)

    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 400
    assert upload(soccer_inspector, team, 1, slot="side").status_code == 302
    side = Photo.objects.get(slot="side")
    assert side.inspection is None  # not part of what the recorded inspection asked
    assert soccer_inspector.post(page_url(team), {"robot": 1, **FULL_PASS}).status_code == 302
    side.refresh_from_db()
    assert side.inspection_id == recorded.pk  # the same-day record, re-recorded
    recorded.refresh_from_db()
    assert [s["key"] for s in recorded.checklist_version.photo_slots] == ["side"]


def test_a_photo_for_a_pre_match_inspection_joins_that_inspection(soccer_inspector, before_each):
    """A robot with an earlier pre-match record today: a photo taken on the next match's form
    is that inspection's, not the earlier record's."""
    match, team = before_each, before_each.home_team
    key = f"match:{match.pk}"
    robot = RobotFactory(team=team, number=1)
    earlier = InspectionFactory(
        robot=robot, occasion="match:0", inspection_date=tournament_today(team.league.tournament)
    )
    url = reverse(
        "inspection:photo_upload", kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk}
    )
    assert (
        'name="occasion"'
        in soccer_inspector.get(page_url(team, 1, new=1, occasion=key))
        .content.decode()
        .split("data-photo-upload")[1]
        .split("</form>")[0]
    )
    soccer_inspector.post(url, {"image": png(), "robot": 1, "occasion": key})
    photo = Photo.objects.get()
    assert photo.inspection is None
    response = soccer_inspector.post(page_url(team), {"robot": 1, "occasion": key, **FULL_PASS})
    assert response.status_code == 302
    photo.refresh_from_db()
    assert photo.inspection == Inspection.objects.get(occasion=key) != earlier
