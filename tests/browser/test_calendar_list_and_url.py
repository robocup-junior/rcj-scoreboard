"""The calendar's list view and its address: the day tabs, the list after the page re-reads its
data, and the referee calendar's filters surviving a switch of view."""

import datetime as dt
import re
import zoneinfo
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.locations import room
from core.models import TeamEvent
from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory, RefereeFactory

HALF_HOUR = dt.timedelta(minutes=30)


def at(tournament, day, hour, minute=0):
    """Tournament day ``day`` (0 = the first) at ``hour:minute``, in the tournament's zone."""
    date = tournament.start_date + dt.timedelta(days=day)
    return dt.datetime.combine(
        date, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def day_tab(page, tournament, day):
    date = tournament.start_date + dt.timedelta(days=day)
    return page.get_by_role("button", name=f"{date:%a} {date.day} {date:%b}", exact=True)


def query_of(page):
    return parse_qs(urlsplit(page.url).query)


@pytest.mark.parametrize("filters", ["count_two_leagues_two_referees", "per_three_referees"])
def test_referee_calendar_keeps_repeated_filters_when_the_view_changes(host_page, smoke, filters):
    page = host_page
    t = smoke.tournament
    other = LeagueFactory(tournament=t, abbrev="OTH", name="Other League")
    refs = [RefereeFactory(tournament=t) for _ in range(3)]
    if filters == "count_two_leagues_two_referees":
        query = [
            ("mode", "count"),
            ("league", smoke.league.pk),
            ("league", other.pk),
            ("referee", refs[0].pk),
            ("referee", refs[1].pk),
            ("experience", "very"),
            ("q", "Anna"),
        ]
    else:
        query = [
            ("mode", "per"),
            ("league", other.pk),
            *[("referee", r.pk) for r in refs],
            ("experience", "experienced"),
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
    assert "q" in expected or "q" not in found

    day_tab(page, t, 1).click()
    expect(page).to_have_url(re.compile(r"[?&]day="))
    found = query_of(page)
    assert {key: found.get(key) for key in expected} == expected
    assert found["view"] == ["list"]

    page.get_by_role("button", name="Calendar", exact=True).click()
    expect(page).to_have_url(re.compile(r"[?&]view=calendar(&|$)"))
    assert {key: query_of(page).get(key) for key in expected} == expected


@pytest.fixture
def two_days(smoke):
    t = smoke.tournament
    table = FieldFactory(tournament=t, name="Table A")
    first = MatchFactory(
        stage=smoke.stage, field=table, scheduled_start=at(t, 0, 9), duration=HALF_HOUR
    )
    second = MatchFactory(
        stage=smoke.stage, field=table, scheduled_start=at(t, 1, 10), duration=HALF_HOUR
    )
    briefing = TeamEvent.objects.create(
        tournament=t,
        name="Day two briefing",
        starts_at=at(t, 1, 8),
        ends_at=at(t, 1, 8, 30),
    )
    briefing.fields.set([room(t, "Main hall")])
    briefing.leagues.set([smoke.league])
    return {0: [f"match:{first.pk}"], 1: [f"match:{second.pk}", f"event:{briefing.pk}"]}


@pytest.mark.parametrize("day", [0, 1])
def test_list_day_tab_shows_only_that_day_and_whole_tournament_shows_every_day(
    host_page, smoke, two_days, day
):
    page = host_page
    t = smoke.tournament
    page.goto(f"/t/{t.slug}/calendar/?view=list")

    def section(d):
        return page.locator(f'[data-list-day="{t.start_date + dt.timedelta(days=d)}"]')

    def rows(d):
        return [page.locator(f'[data-item="{key}"]') for key in two_days[d]]

    # The page opens on one day (the first): the second day's rows wait for its tab.
    for row in rows(0):
        expect(row).to_be_visible()
    for row in rows(1):
        expect(row).to_be_hidden()

    day_tab(page, t, day).click()
    other = 1 - day
    expect(section(day)).to_be_visible()
    expect(section(other)).to_be_hidden()
    expect(section(2)).to_be_hidden()
    for row in rows(day):
        expect(row).to_be_visible()
    for row in rows(other):
        expect(row).to_be_hidden()

    page.get_by_role("button", name="Whole tournament", exact=True).click()
    for d in (0, 1, 2):
        expect(section(d)).to_be_visible()
    for d in (0, 1):
        for row in rows(d):
            expect(row).to_be_visible()


@pytest.mark.parametrize(
    "hour, minute, new_table", [(14, 0, None), (8, 0, "Table B")], ids=["later", "other_table"]
)
def test_list_shows_another_editors_move_after_the_page_reloads_its_data(
    host_page, smoke, hour, minute, new_table
):
    """Make internal on one row makes the page re-read its data: the list then shows where and
    when another editor put a second match, not the time and field it showed before."""
    page = host_page
    t = smoke.tournament
    table_a = FieldFactory(tournament=t, name="Table A")
    FieldFactory(tournament=t, name="Table B")
    mine = MatchFactory(
        stage=smoke.stage, field=table_a, scheduled_start=at(t, 0, 9), duration=HALF_HOUR
    )
    theirs = MatchFactory(
        stage=smoke.stage, field=table_a, scheduled_start=at(t, 0, 10), duration=HALF_HOUR
    )
    page.goto(f"/t/{t.slug}/calendar/?view=list")
    row = page.locator(f'[data-item="match:{theirs.pk}"]')
    expect(row.locator(".cal2-time")).to_have_text("10:00-10:30")
    expect(row.locator(".cal2-where")).to_have_text("Table A")

    moved = Match.objects.get(pk=theirs.pk)  # another editor moves it
    moved.scheduled_start = at(t, 0, hour, minute)
    if new_table:
        moved.field = t.fields.get(name=new_table)
    moved.save()

    page.locator(f'[data-item="match:{mine.pk}"]').get_by_role("checkbox").check()
    page.get_by_label("What to do with the ticked matches").select_option(label="Make internal")
    page.get_by_role("button", name="Make internal 1", exact=True).click()
    page.locator('.rcj-dialog [data-rcj="action"]').click()

    end = at(t, 0, hour, minute) + HALF_HOUR
    expect(row.locator(".cal2-time")).to_have_text(f"{hour:02d}:{minute:02d}-{end:%H:%M}")
    expect(row.locator(".cal2-where")).to_have_text(new_table or "Table A")
    expect(page.locator(f'[data-item="match:{mine.pk}"]')).to_be_visible()
