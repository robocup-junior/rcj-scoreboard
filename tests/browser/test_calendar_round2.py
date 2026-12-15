"""Calendar round 2 (#553): the filters and Show by change the page in place (no reload, the URL
follows), and the Shift dialog previews on the grid, where Cancel leaves everything and Apply
moves the matches."""

import datetime as dt
import re
import time
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import Match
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


def test_league_pick_list_and_show_by_change_the_page_in_place(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    other = LeagueFactory(tournament=t, abbrev="OTH", name="Other League")
    mine = place(smoke, "Table A", 10)
    page.goto(f"/t/{t.slug}/calendar/?view=list&day={t.start_date.isoformat()}")
    page.evaluate("window.__noReload = 1")
    row = page.locator(f'[data-item="match:{mine.pk}"]')
    expect(row).to_be_visible()

    # Tick the other league and hide the rest: the Smoke League's row goes, without a reload.
    page.locator("[data-league-summary]").click()
    page.locator(f'#cal2-leagues input[value="{other.pk}"]').check()
    page.locator("[data-league-others]").check()
    expect(row).to_be_hidden()
    expect(page.locator("[data-league-summary]")).to_have_text("Leagues: OTH")
    expect(page).to_have_url(re.compile(rf"hide=l%3A{smoke.league.pk}"))
    assert page.evaluate("window.__noReload") == 1

    # Show by Team comes from the server (the data endpoint), still in place.
    page.locator("[data-league-summary]").click()  # close the drop-down
    page.locator('[data-view-btn="calendar"]').click()
    pick(page.locator("[data-by-select]"), value="team")
    expect(page.locator('[data-by-select] input[value="team"]')).to_be_checked()
    expect(page).to_have_url(re.compile(r"by=team"))
    assert page.evaluate("window.__noReload") == 1


def _select_and_preview(page, a, b, minutes):
    page.locator(f'.cal2-m[data-key="match:{a.pk}"]').click()
    page.locator(f'.cal2-m[data-key="match:{b.pk}"]').click(modifiers=["Control"])
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    page.locator("[data-shift-btn]").click()
    dialog = page.locator("#cal2-shift")
    expect(dialog).to_be_visible()
    page.locator("[data-shift-minutes]").fill(str(minutes))
    page.locator("[data-shift-go]").click()
    expect(page.locator("[data-shift-bar]")).to_be_visible()


@pytest.mark.console_errors_ok("the shift of published matches asks first: the question is a 409")
def test_shift_preview_draws_on_the_grid_cancel_keeps_apply_moves(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    a, b = place(smoke, "Table A", 10), place(smoke, "Table B", 10)
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")

    _select_and_preview(page, a, b, 30)
    ghosts = page.locator(".cal2-shiftghost")
    expect(ghosts).to_have_count(2)
    expect(ghosts.first).to_contain_text("10:30")
    page.locator("[data-shift-cancel]").click()
    expect(ghosts).to_have_count(0)
    expect(page.locator("[data-shift-bar]")).to_be_hidden()
    for match in (a, b):
        match.refresh_from_db()
        assert match.scheduled_start == at(t, 10)

    _select_and_preview(page, a, b, 30)
    page.locator("[data-shift-apply]").click()
    # Apply sends the same request as a drag of the selection: published matches ask first.
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Move 2 matches")
    dialog.get_by_role("checkbox").check()
    dialog.locator('[data-rcj="action"]').click()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if all(Match.objects.get(pk=m.pk).scheduled_start == at(t, 10, 30) for m in (a, b)):
            break
        page.wait_for_timeout(200)
    for match in (a, b):
        match.refresh_from_db()
        assert match.scheduled_start == at(t, 10, 30)


def test_a_shift_across_midnight_previews_on_the_next_day(host_page, smoke):
    """The outline sits where Apply saves the match: a day later, at the same time."""
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    t.end_date = t.start_date + dt.timedelta(days=1)
    t.save()
    a, b = place(smoke, "Table A", 10), place(smoke, "Table B", 10)
    page.goto(f"/t/{t.slug}/calendar/?day=tour")

    _select_and_preview(page, a, b, 24 * 60)
    next_day = (t.start_date + dt.timedelta(days=1)).isoformat()
    ghosts = page.locator(f'.cal2-dbody[data-day="{next_day}"] .cal2-shiftghost')
    expect(ghosts).to_have_count(2)
    expect(ghosts.first).to_contain_text("10:00")
    first_day = page.locator(f'.cal2-dbody[data-day="{t.start_date.isoformat()}"] .cal2-shiftghost')
    expect(first_day).to_have_count(0)


def test_a_shift_previews_in_the_team_view_too(host_page, smoke):
    """In Show by Team each team's copy of a match gets its outline."""
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    a, b = place(smoke, "Table A", 10), place(smoke, "Table B", 10)
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}&by=team")

    page.locator(f'.cal2-m[data-key="match:{a.pk}"]').first.click()
    page.locator(f'.cal2-m[data-key="match:{b.pk}"]').first.click(modifiers=["Control"])
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    page.locator("[data-shift-btn]").click()
    page.locator("[data-shift-minutes]").fill("30")
    page.locator("[data-shift-go]").click()
    expect(page.locator("[data-shift-bar]")).to_be_visible()
    cards = page.locator(
        f'.cal2-card[data-key="match:{a.pk}"], .cal2-card[data-key="match:{b.pk}"]'
    )
    expect(page.locator(".cal2-shiftghost")).to_have_count(cards.count())
    assert cards.count() >= 2
    expect(page.locator(".cal2-shiftghost").first).to_contain_text("10:30")


def test_the_match_panel_names_the_field_in_the_team_view(host_page, smoke):
    """By Team the columns are teams; the panel still names the match's field."""
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    a = place(smoke, "Table A", 10)
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}&by=team")
    page.locator(f'.cal2-m[data-key="match:{a.pk}"]').first.click()
    expect(page.locator("[data-match-panel] [data-mp-where]")).to_contain_text("Table A")
