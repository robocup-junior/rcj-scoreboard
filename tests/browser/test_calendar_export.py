"""Calendar exports use the current browser filters and the browser's print layout."""

import csv
import datetime as dt
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import Stage, TeamEvent
from core.publish.state import set_published
from core.team_events.writes import set_cancelled
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import MatchFactory
from tests.browser.picklist import pick


def _at(tournament):
    return dt.datetime.combine(
        tournament.start_date, dt.time(9, 15), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def _download(page):
    with page.expect_download() as download:
        page.locator("[data-export-csv]").click()
    with download.value.path().open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _exclude(page, key, label):
    field = page.locator(f'[data-choices="{key}"]')
    field.locator("[data-pl-pop-btn]").click()
    field.get_by_role("checkbox", name=label).uncheck()
    page.keyboard.press("Escape")


def test_staff_csv_combines_live_calendar_filters_and_export_choices(host_page, smoke):
    """The League picker changes the active filter in the browser without reloading."""
    page = host_page
    t = smoke.tournament
    start = _at(t)
    # The smoke matches sit on today, outside the tournament dates, so the calendar would show
    # that day too; put them on the second day, which the export leaves out below.
    for i, match in enumerate(smoke.matches):
        match.scheduled_start = start + dt.timedelta(days=1, minutes=15 * i)
        match.save()
    other = LeagueFactory(tournament=t)
    hall = room(t, "Main hall")
    briefing = '=Briefing, "East"'
    for title, day, league, place in (
        (briefing, 0, smoke.league, hall),
        ("Wrong day", 1, smoke.league, hall),
        ("Other league", 0, other, hall),
        ("Other room", 0, smoke.league, room(t, "West")),
    ):
        when = start + dt.timedelta(days=day)
        event = TeamEvent.objects.create(
            tournament=t, name=title, starts_at=when, ends_at=when + dt.timedelta(minutes=30)
        )
        event.leagues.set([league])
        event.fields.set([place])

    page.goto(f"/t/{t.slug}/calendar/?view=list&day=tour")
    page.locator("[data-league-summary]").click()
    page.locator(f'#cal2-leagues input[value="{smoke.league.pk}"]').check()
    page.locator("[data-league-summary]").click()
    page.locator("[data-export-open]").click()
    _exclude(page, "locations", "West")
    _exclude(page, "days", (start + dt.timedelta(days=1)).strftime("%A"))
    [row] = _download(page)
    assert row["Item"] == "'" + briefing
    assert (row["Location"], row["League"], row["Start"]) == ("Main hall", "SMK", "09:15")


def test_public_print_splits_shared_event_across_its_published_locations(page, smoke):
    """Print media must hide the application and start a fresh sheet for each room."""
    t = smoke.tournament
    t.is_public = True
    t.save()
    start = _at(t)
    event = TeamEvent.objects.create(
        tournament=t,
        name="Briefing",
        public=True,
        starts_at=start,
        ends_at=start + dt.timedelta(hours=1),
    )
    event.fields.set([room(t, "East"), room(t, "West")])
    set_published([event], "publish")
    event.name = "Unpublished edit"
    event.save()

    page.goto(reverse("tournament:dashboard", kwargs={"slug": t.slug}))
    page.locator("[data-export-open]").click()
    pick(page.locator("[data-export-group]"), value="location")
    page.evaluate("window.print = () => window.printRequested = true")
    page.locator("[data-export-print]").click()
    assert page.evaluate("window.printRequested")
    page.emulate_media(media="print")
    sheets = page.locator("#cal2-paper section")
    expect(sheets).to_have_count(2)
    expect(sheets.last).to_have_css("break-before", "page")
    for sheet, name in zip(sheets.all(), ["East", "West"], strict=True):
        expect(sheet).to_contain_text(name)
        expect(sheet).to_contain_text("Briefing")
        expect(sheet).not_to_contain_text("Unpublished edit")
    expect(page.locator("#cal-app")).to_be_hidden()


def test_a_match_shown_in_two_team_columns_exports_once_with_its_field(host_page, smoke):
    """Show by Team copies matches to their teams' columns in the grid."""
    t = smoke.tournament
    field = smoke.matches[0].field
    MatchFactory(stage=smoke.stage, field=field, scheduled_start=_at(t), code="Match-1")
    host_page.goto(f"/t/{t.slug}/calendar/?by=team")
    host_page.locator("[data-export-open]").click()
    [row] = _download(host_page)
    assert (row["Item"], row["Location"]) == ("Match-1", field.name)


def test_mixed_audience_matches_the_same_selected_team_and_league(host_page, smoke):
    """The two pickers must agree on one column even for a card that also spans other teams."""
    t = smoke.tournament
    start = _at(t)
    alpha = smoke.matches[0].home_team
    other = LeagueFactory(tournament=t, name="Rescue Line", league_type="rescue")
    beta = TeamFactory(league=other, name="Beta")
    event = TeamEvent.objects.create(
        tournament=t, name="Briefing", starts_at=start, ends_at=start + dt.timedelta(minutes=15)
    )
    event.teams.set([beta])
    event.leagues.set([smoke.league])
    host_page.goto(f"/t/{t.slug}/calendar/?by=team&team={alpha.pk}&team={beta.pk}")
    host_page.locator("[data-export-open]").click()
    _exclude(host_page, "columns", alpha.name)
    [row] = _download(host_page)
    assert (row["Teams"], row["League"]) == ("Beta", other.abbrev)
    _exclude(host_page, "leagues", other.name)
    expect(host_page.locator("[data-export-csv]")).to_be_disabled()


def test_staff_export_marks_pending_cancellation_and_draft_run(host_page, smoke):
    """The staff download labels unpublished changes that a public calendar cannot show."""
    t = smoke.tournament
    start = _at(t)
    event = TeamEvent.objects.create(
        tournament=t, name="Interview", starts_at=start, ends_at=start + dt.timedelta(minutes=15)
    )
    set_published([event], "publish")
    set_cancelled(t, event, cancelled=True)
    league = LeagueFactory(tournament=t, league_type="rescue")
    stage = StageFactory(
        league=league, league_app="rescue", stage_type="line", status=Stage.Status.DRAFT
    )
    run = RescueRunFactory(stage=stage, team=TeamFactory(league=league), start_time=start)
    host_page.goto(f"/t/{t.slug}/calendar/")
    host_page.locator("[data-export-open]").click()
    assert {row["Item"]: row["Status"] for row in _download(host_page)} == {
        "Interview": "Cancelled · Changed since published",
        f"#{run.reference}": "Draft",
    }


def test_referee_count_blocks_export_in_the_available_column(host_page, smoke):
    """Show by People, Count: each block is the referees available then, not a place."""
    t = smoke.tournament
    host_page.goto(f"/t/{t.slug}/calendar/?by=people&mode=count&day=tour")
    host_page.locator("[data-export-open]").click()
    rows = _download(host_page)
    assert rows and {row["Location"] for row in rows} == {"Available"}
    assert {row["Item"] for row in rows} == {"0 available"}
