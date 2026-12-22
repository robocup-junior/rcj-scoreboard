"""The calendar's list view and its address: the day tabs, the list after the page re-reads its
data, and the referee calendar's filters surviving a switch of view."""

import datetime as dt
import re
import zoneinfo
from urllib.parse import parse_qs, urlencode, urlsplit

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests.browser.picklist import pick

HALF_HOUR = dt.timedelta(minutes=30)


def at(tournament, day, hour, minute=0):
    """Tournament day ``day`` (0 = the first) at ``hour:minute``, in the tournament's zone."""
    date = tournament.start_date + dt.timedelta(days=day)
    return dt.datetime.combine(
        date, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def pick_day(page, tournament, day):
    date = tournament.start_date + dt.timedelta(days=day)
    pick(page.locator("[data-day-select]"), value=date.isoformat())


def query_of(page):
    return parse_qs(urlsplit(page.url).query)


def test_referee_calendar_keeps_repeated_filters_when_the_view_changes(host_page, smoke):
    page = host_page
    t = smoke.tournament
    other = LeagueFactory(tournament=t, abbrev="OTH", name="Other League")
    refs = [RefereeFactory(tournament=t) for _ in range(3)]
    queries = [  # one query with a count, two leagues and two referees; one with all per referee
        [
            ("mode", "count"),
            ("league", smoke.league.pk),
            ("league", other.pk),
            ("referee", refs[0].pk),
            ("referee", refs[1].pk),
            ("experience", "very"),
            ("q", "Anna"),
        ],
        [
            ("mode", "per"),
            ("league", other.pk),
            *[("referee", r.pk) for r in refs],
            ("experience", "experienced"),
        ],
    ]
    for query in queries:
        expected = {}
        for key, value in query:
            expected.setdefault(key, []).append(str(value))

        page.goto(
            reverse("tournament:calendar_referees", kwargs={"slug": t.slug})
            + "?"
            + urlencode(query)
        )
        page.get_by_role("button", name="List", exact=True).click()
        expect(page).to_have_url(re.compile(r"[?&]view=list(&|$)"))
        found = query_of(page)
        assert {key: found.get(key) for key in expected} == expected
        assert "q" in expected or "q" not in found

        pick_day(page, t, 1)
        expect(page).to_have_url(re.compile(r"[?&]day="))
        found = query_of(page)
        assert {key: found.get(key) for key in expected} == expected
        assert found["view"] == ["list"]

        page.get_by_role("button", name="Calendar", exact=True).click()
        expect(page).to_have_url(re.compile(r"[?&]view=calendar(&|$)"))
        assert {key: query_of(page).get(key) for key in expected} == expected


def test_list_day_tabs_and_whole_tournament_then_another_editors_move_after_a_reload(
    host_page, smoke
):
    """The list's Day drop-down shows one day or all; then Unpublish on one row makes the page
    re-read its data: the list shows where and when another editor put two matches (one later,
    one on another table), not the time and field it showed before."""
    page = host_page
    t = smoke.tournament
    table_a = FieldFactory(tournament=t, name="Table A")
    table_b = FieldFactory(tournament=t, name="Table B")
    mine = MatchFactory(
        stage=smoke.stage, field=table_a, scheduled_start=at(t, 0, 9), duration=HALF_HOUR
    )
    later = MatchFactory(
        stage=smoke.stage, field=table_a, scheduled_start=at(t, 0, 10), duration=HALF_HOUR
    )
    other_table = MatchFactory(
        stage=smoke.stage, field=table_a, scheduled_start=at(t, 0, 11), duration=HALF_HOUR
    )
    second = MatchFactory(
        stage=smoke.stage, field=table_a, scheduled_start=at(t, 1, 10), duration=HALF_HOUR
    )
    briefing = TeamEvent.objects.create(
        tournament=t, name="Day two briefing", starts_at=at(t, 1, 8), ends_at=at(t, 1, 8, 30)
    )
    briefing.fields.set([room(t, "Main hall")])
    briefing.leagues.set([smoke.league])
    days = {
        0: [f"match:{m.pk}" for m in (mine, later, other_table)],
        1: [f"match:{second.pk}", f"event:{briefing.pk}"],
    }
    page.goto(f"/t/{t.slug}/calendar/?view=list")

    def section(d):
        return page.locator(f'[data-list-day="{t.start_date + dt.timedelta(days=d)}"]')

    def rows(d):
        return [page.locator(f'[data-item="{key}"]') for key in days[d]]

    # The page opens on one day (the first): the second day's rows wait for its tab.
    for row in rows(0):
        expect(row).to_be_visible()
    for row in rows(1):
        expect(row).to_be_hidden()

    for day in (1, 0):
        pick_day(page, t, day)
        other = 1 - day
        expect(section(day)).to_be_visible()
        expect(section(other)).to_be_hidden()
        expect(section(2)).to_be_hidden()
        for row in rows(day):
            expect(row).to_be_visible()
        for row in rows(other):
            expect(row).to_be_hidden()

    pick(page.locator("[data-day-select]"), value="tour")
    for d in (0, 1, 2):
        expect(section(d)).to_be_visible()
    for d in (0, 1):
        for row in rows(d):
            expect(row).to_be_visible()
    pick_day(page, t, 0)

    # Stage: another editor moves two matches; Unpublish on a third row re-reads the data.
    row_later = page.locator(f'[data-item="match:{later.pk}"]')
    row_other = page.locator(f'[data-item="match:{other_table.pk}"]')
    expect(row_later.locator(".cal2-time")).to_have_text("10:00-10:30")
    expect(row_later.locator(".cal2-where")).to_have_text("Table A")
    moved = Match.objects.get(pk=later.pk)
    moved.scheduled_start = at(t, 0, 14)
    moved.save()
    moved = Match.objects.get(pk=other_table.pk)
    moved.scheduled_start, moved.field = at(t, 0, 8), table_b
    moved.save()

    page.locator(f'[data-item="match:{mine.pk}"]').get_by_role("checkbox").check()
    page.locator("[data-pub-open]").click()
    page.get_by_role("menuitem", name="Unpublish the selected").click()
    page.locator('.rcj-dialog [data-rcj="action"]').click()

    expect(row_later.locator(".cal2-time")).to_have_text("14:00-14:30")
    expect(row_later.locator(".cal2-where")).to_have_text("Table A")
    expect(row_other.locator(".cal2-time")).to_have_text("08:00-08:30")
    expect(row_other.locator(".cal2-where")).to_have_text("Table B")
    expect(page.locator(f'[data-item="match:{mine.pk}"]')).to_be_visible()
