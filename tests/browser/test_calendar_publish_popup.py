"""The calendar's publish pop-up (MAIL-C a) publishes what it previewed: should the selection
change while the (modal) pop-up is open, confirming still publishes the items the preview
listed. A ``?publish=`` link opens the pop-up, also for a cancelled item."""

import datetime as dt
import time
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.locations import room
from core.models import TeamEvent
from core.team_events import publish_events, set_cancelled


def item(smoke, name, hour):
    t = smoke.tournament
    start = dt.datetime.combine(t.start_date, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    ev = TeamEvent.objects.create(
        tournament=t, name=name, starts_at=start, ends_at=start + dt.timedelta(minutes=30)
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def calendar(smoke, **query):
    base = reverse("tournament:calendar", kwargs={"slug": smoke.tournament.slug})
    return base + "?" + "&".join(f"{k}={v}" for k, v in query.items())


def test_confirming_publishes_what_the_preview_showed_not_the_new_selection(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    a, b = item(smoke, "Briefing A", 10), item(smoke, "Briefing B", 11)
    assert a.is_draft and b.is_draft
    page.goto(calendar(smoke, view="list", day=smoke.tournament.start_date.isoformat()))

    def box(ev):
        return page.locator(f'[data-item="event:{ev.pk}"] [data-row-select]')

    box(a).check()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    page.locator("[data-pub-open]").click()
    page.get_by_role("menuitem", name="Publish the selected").click()
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Publish 1 change")
    expect(popup).to_contain_text("Briefing A")

    # The selection changes to B under the (modal) pop-up before the confirmation.
    box(a).evaluate("e => e.click()")
    box(b).evaluate("e => e.click()")
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    popup.locator('[data-pub-notice="none"]').click()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and TeamEvent.objects.get(pk=a.pk).is_draft:
        page.wait_for_timeout(200)
    a.refresh_from_db()
    b.refresh_from_db()
    assert not a.is_draft, "the previewed item is published"
    assert b.is_draft, "the item selected afterwards is not"


def test_a_publish_link_opens_the_popup_for_a_cancelled_item(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    ev = item(smoke, "Cancelled walk", 10)
    publish_events(smoke.tournament, [ev])
    set_cancelled(smoke.tournament, ev, cancelled=True)
    page.goto(
        calendar(smoke, publish=f"event:{ev.pk}", day=smoke.tournament.start_date.isoformat())
    )
    popup = page.locator("#cal2-publish")
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Cancelled walk")
