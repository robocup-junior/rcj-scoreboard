"""#178: the read-only calendar on the public dashboard opens a pop-up and changes nothing."""

import datetime
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.publish.state import set_published
from tests.browser.picklist import pick


def test_a_visitor_opens_an_item_s_pop_up_and_nothing_moves(page, smoke):
    t = smoke.tournament
    t.is_public = True
    t.save()
    start = datetime.datetime.combine(
        t.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(t.timezone)
    )
    item = TeamEvent.objects.create(
        tournament=t,
        name="Opening ceremony",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
        public=True,
    )
    item.fields.set([room(t, "Main hall")])
    set_published([item], "publish")

    page.goto(reverse("tournament:dashboard", kwargs={"slug": t.slug}))
    url = page.url
    pick(page.locator("[data-day-select]"), value="tour")
    page.click('[data-view-btn="list"]')
    row = page.locator("[data-list-host] [data-item]", has_text="Opening ceremony")
    row.click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Opening ceremony")
    expect(dialog).to_contain_text("Main hall")
    expect(dialog).to_contain_text("For everyone")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(row).to_be_focused()

    page.click('[data-view-btn="calendar"]')
    card = page.locator("#cal-app .cal2-card", has_text="Opening ceremony")
    card.focus()
    page.keyboard.press("Enter")
    expect(dialog).to_contain_text("Opening ceremony")
    assert page.locator("#cal-app [draggable=true]").count() == 0
    assert page.url == url
