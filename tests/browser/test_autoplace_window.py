"""The round and the "Not before" / "Not after" inputs of Schedule automatically sit outside the
page's main form and join it by the ``form`` attribute: only a browser shows they are sent."""

import datetime as dt
import zoneinfo

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import StageRound
from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.schedule.timing import effective_match_duration
from soccer.tests.factories import FieldAvailabilityFactory, MatchFactory, make_soccer_stage
from tests.browser.picklist import pick


def test_auto_place_sends_the_typed_round_and_time_window(host_page, live_server, smoke):
    page = host_page
    tournament = smoke.tournament
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, league=smoke.league)
    FieldAvailabilityFactory(
        field=smoke.matches[0].field,
        date=tournament.start_date,
        starts_at=dt.time(9),
        ends_at=dt.time(17),
    )
    teams = [TeamFactory(league=smoke.league) for _ in range(4)]
    for team in teams:
        StageEntryFactory(
            stage=stage, team=team, frozen_at=timezone.now() + dt.timedelta(seconds=5)
        )
    rounds = [StageRound.objects.create(stage=stage, index=i) for i in (1, 2)]
    for stage_round in rounds:
        for home, away in (teams[:2], teams[2:]):
            MatchFactory(
                stage=stage,
                stage_round=stage_round,
                home_team=home,
                away_team=away,
                scheduled_start=None,
                field=None,
            )
    zone = zoneinfo.ZoneInfo(tournament.timezone)
    opens, closes = (
        dt.datetime.combine(tournament.start_date, dt.time(hour), tzinfo=zone) for hour in (13, 15)
    )
    path = reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": smoke.league.abbrev, "pk": stage.pk},
    )
    page.goto(live_server.url + path)

    pick(page.locator("#autoplace-rounds"), "Round 1 only (2 matches)")
    page.get_by_label("Not before").fill(f"{opens:%Y-%m-%dT%H:%M}")
    page.get_by_label("Not after").fill(f"{closes:%Y-%m-%dT%H:%M}")
    page.get_by_role("button", name="Auto-place").click()
    expect(page).not_to_have_url(live_server.url + path)

    placed = Match.objects.filter(stage=stage, scheduled_start__isnull=False)
    assert [match.stage_round.index for match in placed] == [1, 1]
    for match in placed:
        assert opens <= match.scheduled_start
        assert match.scheduled_start + effective_match_duration(match) <= closes
