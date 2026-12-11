"""Played matches without a time wait at the top of the calendar's tray, under their own heading;
collapsed, the heading opens again when the matches under it change."""

from playwright.sync_api import expect

from soccer.tests.factories import report_match


def test_the_played_heading_opens_again_when_its_matches_change(host_page, smoke):
    first, second = smoke.matches[0], smoke.matches[1]
    report_match(first, 1, 0, scheduled_start=None, field=None)
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/calendar/")
    page.wait_for_function("window.RCJCalendar && RCJCalendar.data().unplaced.length > 0")
    box = page.locator("[data-tray-played]")
    expect(box).to_be_visible()
    expect(box.locator("summary")).to_have_text("Played matches without a time or field")
    expect(box.locator("li")).to_have_count(1)
    expect(box.locator("li")).to_contain_text(first.code)
    # Draggable back onto the calendar, like the other matches in the tray.
    expect(box.locator("li")).to_have_attribute("draggable", "true")

    box.locator("summary").click()
    expect(box).to_have_js_property("open", False)
    page.evaluate("RCJCalendar.reload()")  # the same matches: it stays collapsed
    expect(box).to_have_js_property("open", False)

    report_match(second, 2, 0, scheduled_start=None, field=None)
    page.evaluate("RCJCalendar.reload()")
    expect(box.locator("li")).to_have_count(2)
    expect(box).to_have_js_property("open", True)
