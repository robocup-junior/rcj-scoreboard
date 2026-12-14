"""The tray of the Calendar (Matches without a time): its Rounds pick list filters it in place, and
there is no separate "form" link. A match is scheduled on the calendar itself, so clicking it in the
tray selects it and opens its panel."""

import re

from playwright.sync_api import expect

from core.tests.factories import StageFactory
from soccer.tests.factories import MatchFactory

SELECTED = re.compile(r"\bsel\b")


def test_the_tray_filters_by_round_and_a_click_selects_the_match(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    finals = StageFactory(league=smoke.league, name="Finals")
    group = MatchFactory(stage=smoke.stage, scheduled_start=None)
    final = MatchFactory(stage=finals, scheduled_start=None)
    page.goto(f"/t/{t.slug}/calendar/?view=calendar")

    tray = page.locator("[data-tray]")
    group_item = tray.locator(".cal2-tm", has_text=group.code)
    final_item = tray.locator(".cal2-tm", has_text=final.code)
    expect(group_item).to_be_visible()
    expect(final_item).to_be_visible()
    expect(tray.get_by_role("link", name="form")).to_have_count(0)
    expect(final_item.get_by_role("link")).to_have_count(0)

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
