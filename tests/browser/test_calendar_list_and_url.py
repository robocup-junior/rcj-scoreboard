"""The calendar's list view and its address: the day tabs, the list after the page re-reads its
data (once for several items unplaced together), and the referee calendar's filters surviving a
switch of view."""

import datetime as dt
import re
import zoneinfo
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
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
    refs = [RefereeFactory(tournament=t) for _ in range(2)]
    query = [  # a count, two leagues, two referees, an experience and a search
        ("mode", "count"),
        ("league", smoke.league.pk),
        ("league", other.pk),
        ("referee", refs[0].pk),
        ("referee", refs[1].pk),
        ("experience", "very"),
        ("q", "Anna"),
    ]
    expected = {}
    for key, value in query:
        expected.setdefault(key, []).append(str(value))

    page.goto(
        reverse("tournament:calendar_referees", kwargs={"slug": t.slug}) + "?" + urlencode(query)
    )
    page.get_by_role("button", name="List", exact=True).click()
    expect(page).to_have_url(re.compile(r"[?&]view=list(&|$)"))
    found = query_of(page)
    assert {key: found.get(key) for key in expected} == expected

    pick_day(page, t, 1)
    expect(page).to_have_url(re.compile(r"[?&]day="))
    found = query_of(page)
    assert {key: found.get(key) for key in expected} == expected
    assert found["view"] == ["list"]

    page.get_by_role("button", name="Calendar", exact=True).click()
    expect(page).to_have_url(re.compile(r"[?&]view=calendar(&|$)"))
    assert {key: query_of(page).get(key) for key in expected} == expected


@pytest.mark.console_errors_ok("unplacing a match that someone else moved is a 409 answer")
def test_list_day_tabs_and_whole_tournament_then_another_editors_move_after_a_reload(
    host_page, smoke
):
    """The list's Day drop-down shows one day or all; then Unpublish on one row makes the page
    re-read its data: the list shows where and when another editor put two matches (one later,
    one on another table), not the time and field it showed before. Unplace on several rows
    writes them one by one and re-reads the data once, also when one of them is refused."""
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

    pick_day(page, t, 1)
    expect(section(1)).to_be_visible()
    expect(section(0)).to_be_hidden()
    for row in rows(1):
        expect(row).to_be_visible()
    for row in rows(0):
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

    # Stage: Unplace on the day's rows, while another editor has just moved the 10:00 one. The
    # writes stop at the refused one; the data is read again once and the next try does the rest.
    requests = []
    page.on("request", lambda r: requests.append((r.method, urlsplit(r.url).path.split("/")[-2])))
    toast = page.locator("[data-toast]")
    for row in rows(0):
        row.get_by_role("checkbox").check()
    order = page.evaluate("window.RCJCalendar.selection().map((s) => s.item.id)")
    moved = Match.objects.get(pk=order[1])
    moved.scheduled_start = at(t, 0, 16)
    moved.save()
    page.locator("[data-unplace-btn]").click()
    expect(toast).to_contain_text("1 of 3 items were unscheduled before this one.")
    expect(page.locator(f'[data-item="match:{moved.pk}"] .cal2-time')).to_have_text("16:00-16:30")
    assert requests == [("POST", "unplace"), ("POST", "unplace"), ("GET", "data")]
    placed = Match.objects.filter(pk__in=order, scheduled_start__isnull=False)
    assert {m.pk for m in placed} == set(order[1:])

    requests.clear()
    page.locator("[data-unplace-btn]").click()
    expect(toast).to_contain_text("2 items are unscheduled.")
    expect(section(0).locator("[data-item]")).to_have_count(0)
    assert requests == [("POST", "unplace"), ("POST", "unplace"), ("GET", "data")]
    assert not placed.all().exists()
