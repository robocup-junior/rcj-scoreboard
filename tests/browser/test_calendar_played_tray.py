"""The tray of the Calendar (Matches without a time). Played matches without a time wait at the
top under their own heading; collapsed, the heading opens again when the matches under it change.
The matches still to schedule get a heading of their own, and the stage page does not count the
played ones as still to schedule. Its Rounds pick list filters the tray in place, and there is no
separate "form" link: clicking a match in the tray selects it and opens its panel."""

import re

from playwright.sync_api import expect

from core.tests.factories import StageFactory
from soccer.tests.factories import MatchFactory, report_match
from tests.helpers import change

SELECTED = re.compile(r"\bsel\b")


def test_the_tray_headings_the_round_filter_and_the_stage_page_count(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    first, waiting, third = smoke.matches
    change(waiting, scheduled_start=None)
    finals = StageFactory(league=smoke.league, name="Finals")
    group = MatchFactory(stage=smoke.stage, scheduled_start=None)
    final = MatchFactory(stage=finals, scheduled_start=None)
    page.goto(f"/t/{t.slug}/calendar/?view=calendar")
    page.wait_for_function("window.RCJCalendar && RCJCalendar.data().unplaced.length > 0")
    box = page.locator("[data-tray-played]")
    rest_head = page.locator("[data-tray-rest-head]")

    # Stage: only matches to schedule: no played section, so no heading over them either.
    expect(box).to_be_hidden()
    expect(rest_head).to_be_hidden()

    # Stage: a played match without a time gets the heading, the rest get theirs.
    report_match(first, 1, 0, scheduled_start=None, field=None)
    page.evaluate("RCJCalendar.reload()")
    expect(rest_head).to_be_visible()
    expect(rest_head).to_have_text("Still to schedule")
    expect(page.locator("[data-tray-list] li", has_text=waiting.code)).to_be_visible()
    expect(box).to_be_visible()
    expect(box.locator("summary")).to_have_text("Played matches without a time or field")
    expect(box.locator("li")).to_have_count(1)
    expect(box.locator("li")).to_contain_text(first.code)
    # Draggable back onto the calendar, like the other matches in the tray.
    expect(box.locator("li")).to_have_attribute("draggable", "true")

    # Stage: collapsed, the heading opens again when the matches under it change.
    box.locator("summary").click()
    expect(box).to_have_js_property("open", False)
    page.evaluate("RCJCalendar.reload()")  # the same matches: it stays collapsed
    expect(box).to_have_js_property("open", False)
    report_match(third, 2, 0, scheduled_start=None, field=None)
    page.evaluate("RCJCalendar.reload()")
    expect(box.locator("li")).to_have_count(2)
    expect(box).to_have_js_property("open", True)

    # Stage: the Rounds pick list filters the tray, and a click selects the match.
    tray = page.locator("[data-tray]")
    group_item = tray.locator(".cal2-tm", has_text=group.code)
    final_item = tray.locator(".cal2-tm", has_text=final.code)
    expect(group_item).to_be_visible()
    expect(final_item).to_be_visible()
    expect(tray.locator("[data-tray-none]")).to_be_hidden()  # no round picked
    summary = tray.locator("[data-round-summary]")
    summary.click()
    tray.locator(f'#cal2-rounds input[value="s{finals.pk}"]').check()
    expect(group_item).to_have_count(0)
    expect(final_item).to_be_visible()
    expect(summary).to_have_text("Rounds: 1 picked")
    summary.click()  # close the drop-down
    expect(tray.locator("[data-tray-none]")).to_be_hidden()  # the picked round still shows a match
    final_item.click()
    expect(final_item).to_have_class(SELECTED)
    expect(page.locator("[data-match-panel]")).to_contain_text(final.code)
    page.locator("[data-league-summary]").click()  # Clear filters sits in the Leagues drop-down
    page.locator("[data-clear-filters]").click()
    expect(summary).to_have_text("Rounds: all")
    expect(group_item).to_be_visible()

    # Stage: the stage page does not count the played matches without a time as still to schedule.
    page.goto(f"/t/{t.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    # Two of the stage's matches are played without a time; only the two that wait are counted.
    expect(page.locator(".fx2-step:nth-child(3) .fx2-st")).to_have_text("0 of 2 scheduled")
    # With every match played without a time there is nothing left to schedule.
    report_match(waiting, 3, 0, scheduled_start=None, field=None)
    report_match(group, 4, 0, scheduled_start=None, field=None)
    page.goto(f"/t/{t.slug}/leagues/SMK/stages/{smoke.stage.pk}/schedule/")
    expect(page.locator(".fx2-step:nth-child(3) .fx2-st")).to_have_text("Nothing to schedule")
