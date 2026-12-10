"""The tray of the Calendar (Matches without a time): its Rounds pick list filters it in place, and
each match's code is the link to the match page (no separate "form" link)."""

import re

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import StageFactory
from soccer.tests.factories import MatchFactory


def test_the_tray_filters_by_round_and_the_match_code_opens_the_match_page(host_page, smoke):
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
    schedule_url = reverse("soccer:match_schedule", kwargs={"slug": t.slug, "number": final.number})
    to_match = re.compile(re.escape(schedule_url) + r"\?next=")
    link = final_item.get_by_role("link", name=final.code)
    expect(link).to_have_attribute("href", to_match)

    summary = tray.locator("[data-round-summary]")
    summary.click()
    tray.locator(f'#cal2-rounds input[value="s{finals.pk}"]').check()
    expect(group_item).to_have_count(0)
    expect(final_item).to_be_visible()
    expect(summary).to_have_text("Rounds: 1 picked")
    summary.click()  # close the drop-down

    link.click()
    expect(page).to_have_url(to_match)
