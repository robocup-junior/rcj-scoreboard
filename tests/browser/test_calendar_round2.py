"""Calendar round 2 (#553): the filters and Show by change the page in place (no reload, the URL
follows), and the Shift dialog previews on the grid, where Cancel leaves everything and Apply
moves the matches."""

import datetime as dt
import re
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.tests.factories import FieldFactory, LeagueFactory
from soccer.tests.factories import MatchFactory
from tests.browser.picklist import pick


def at(tournament, hour, minute=0):
    return dt.datetime.combine(
        tournament.start_date, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def place(smoke, name, hour):
    return MatchFactory(
        stage=smoke.stage,
        field=FieldFactory(tournament=smoke.tournament, name=name),
        scheduled_start=at(smoke.tournament, hour),
        duration=dt.timedelta(minutes=30),
    )


def _select_and_preview(page, a, b, minutes):
    page.locator(f'.cal2-m[data-key="match:{a.pk}"]').first.click()
    page.locator(f'.cal2-m[data-key="match:{b.pk}"]').first.click(modifiers=["Control"])
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    page.locator("[data-shift-btn]").click()
    expect(page.locator("#cal2-shift")).to_be_visible()
    page.locator("[data-shift-minutes]").fill(str(minutes))
    page.locator("[data-shift-go]").click()
    expect(page.locator("[data-shift-bar]")).to_be_visible()


@pytest.mark.console_errors_ok("the shift of published matches asks first: the question is a 409")
def test_shift_previews_on_the_grid_and_the_filters_and_show_by_change_the_page_in_place(
    host_page, smoke
):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    t.end_date = t.start_date + dt.timedelta(days=1)
    t.save()
    other = LeagueFactory(tournament=t, abbrev="OTH", name="Other League")
    a, b = place(smoke, "Table A", 10), place(smoke, "Table B", 10)
    page.goto(f"/t/{t.slug}/calendar/?day=tour")
    page.evaluate("window.__noReload = 1")
    ghosts = page.locator(".cal2-shiftghost")

    # Stage: the Shift dialog previews on the grid; Cancel leaves everything.
    _select_and_preview(page, a, b, 30)
    expect(ghosts).to_have_count(2)
    expect(ghosts.first).to_contain_text("10:30")
    page.locator("[data-shift-cancel]").click()
    expect(ghosts).to_have_count(0)
    expect(page.locator("[data-shift-bar]")).to_be_hidden()
    for match in (a, b):
        match.refresh_from_db()
        assert match.scheduled_start == at(t, 10)

    # Stage: Apply sends the same request as a drag of the selection and moves the matches.
    _select_and_preview(page, a, b, 30)
    page.locator("[data-shift-apply]").click()
    dialog = page.locator(".rcj-dialog")  # published matches ask first
    expect(dialog).to_contain_text("Move 2 matches")
    dialog.get_by_role("checkbox").check()
    with page.expect_response(lambda r: r.request.method == "POST" and r.status == 200):
        dialog.locator('[data-rcj="action"]').click()
    for match in (a, b):
        match.refresh_from_db()
        assert match.scheduled_start == at(t, 10, 30)
    # The calendar re-reads after Apply. A shift previewed on the old data is stale (409, no bar).
    page.wait_for_function(
        "(ids) => ids.every((id) => RCJCalendar.data().matches.some("
        "(m) => m.id === id && m.start === 10 * 60 + 30))",
        arg=[a.pk, b.pk],
    )

    # Stage: a shift across midnight previews on the next day, where Apply saves the match: a day
    # later, at the same time.
    _select_and_preview(page, a, b, 24 * 60)
    next_day = (t.start_date + dt.timedelta(days=1)).isoformat()
    next_ghosts = page.locator(f'.cal2-dbody[data-day="{next_day}"] .cal2-shiftghost')
    expect(next_ghosts).to_have_count(2)
    expect(next_ghosts.first).to_contain_text("10:30")
    first_day = page.locator(f'.cal2-dbody[data-day="{t.start_date.isoformat()}"] .cal2-shiftghost')
    expect(first_day).to_have_count(0)
    page.locator("[data-shift-cancel]").click()
    expect(ghosts).to_have_count(0)

    # Stage: Show by Team comes from the server (the data endpoint), still in place.
    pick(page.locator("[data-by-select]"), value="team")
    expect(page.locator('[data-by-select] input[value="team"]')).to_be_checked()
    expect(page).to_have_url(re.compile(r"by=team"))

    # Stage: in Show by Team each team's copy of a match gets its outline.
    _select_and_preview(page, a, b, 30)
    cards = page.locator(
        f'.cal2-card[data-key="match:{a.pk}"], .cal2-card[data-key="match:{b.pk}"]'
    )
    expect(ghosts).to_have_count(cards.count())
    assert cards.count() >= 2
    expect(ghosts.first).to_contain_text("11:00")
    page.locator("[data-shift-cancel]").click()

    # Stage: By Team the columns are teams; the panel still names the match's field.
    page.locator(f'.cal2-m[data-key="match:{a.pk}"]').first.click()
    expect(page.locator("[data-match-panel] [data-mp-where]")).to_contain_text("Table A")

    # Stage: tick the other league and hide the rest: the Smoke League's row goes, no reload.
    page.locator('[data-view-btn="list"]').click()
    row = page.locator(f'[data-item="match:{b.pk}"]')
    expect(row).to_be_visible()
    page.locator("[data-league-summary]").click()
    page.locator(f'#cal2-leagues input[value="{other.pk}"]').check()
    page.locator("[data-league-others]").check()
    expect(row).to_be_hidden()
    expect(page.locator("[data-league-summary]")).to_have_text("Leagues: OTH")
    expect(page).to_have_url(re.compile(rf"hide=l%3A{smoke.league.pk}"))
    assert page.evaluate("window.__noReload") == 1  # no stage reloaded the page
