"""The team inspection page for both sports: robots, photos, the form, the history, roles."""

import datetime
import io
import zoneinfo
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import ChecklistTemplate, Inspection, Photo
from inspection.nav import team_url
from inspection.service import tournament_today
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    LeagueInspectionFactory,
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
