"""The ways into the calendar's publish pop-up besides the list's menu (MAIL-C a): a ``?publish=``
link opens it, also for a cancelled item; an item without a location warns first; the calendar item
page publishes one item in it and takes it back. (Reopening it after a new selection and the names
the public will see: test_calendar_toolbar.py.)"""

import datetime as dt
import zoneinfo

from django.urls import reverse
from playwright.sync_api import expect

from core.fields.locations import room
from core.models import TeamEvent
from core.team_events.writes import publish_events, set_cancelled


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


def test_a_publish_link_the_item_page_and_a_missing_location_each_reach_the_popup(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    day = smoke.tournament.start_date.isoformat()
    popup = page.locator("#cal2-publish")

    # Stage: a publish link opens the pop-up for a cancelled item.
    cancelled = item(smoke, "Cancelled walk", 10)
    publish_events(smoke.tournament, [cancelled])
    set_cancelled(smoke.tournament, cancelled, cancelled=True)
    page.goto(calendar(smoke, publish=f"event:{cancelled.pk}", day=day))
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Cancelled walk")

    # Stage PB-01: an item without a location warns in the shared dialog, not a refusal; the
    # pop-up follows and the item is published without a location.
    bare = item(smoke, "Opening", 11)
    bare.fields.clear()
    page.goto(calendar(smoke, publish=f"event:{bare.pk}", day=day))
    warning = page.locator(".rcj-dialog")
    expect(warning).to_contain_text("Opening does not have a location set.")
    warning.get_by_role("button", name="Publish without location").click()
    expect(popup).to_be_visible()
    expect(popup).to_contain_text("Opening")
    with page.expect_response(lambda resp: resp.request.method == "POST"):
        popup.locator('[data-pub-notice="none"]').click()
    assert not TeamEvent.objects.get(pk=bare.pk).is_draft

    # Stage PB-038: Publish on the item page opens the 'Publish 1 item' pop-up; once published,
    # Unpublish asks in the shared dialog and makes it not published again.
    ev = item(smoke, "Walk-in", 12)
    edit = reverse(
        "tournament:team_event_edit", kwargs={"slug": smoke.tournament.slug, "pk": ev.pk}
    )
    page.goto(edit)
    expect(page.locator("[data-state-badge]")).to_have_text("Not published")
    expect(page.locator("[data-item-take-back]")).to_be_hidden()
    page.locator("[data-item-publish]").click()
    expect(popup).to_be_visible()
    expect(popup.locator("[data-pub-title]")).to_have_text("Publish 1 item")
    with page.expect_response(lambda resp: resp.request.method == "POST"):
        popup.locator('[data-pub-notice="none"]').click()
    assert not TeamEvent.objects.get(pk=ev.pk).is_draft

    page.goto(edit)
    page.wait_for_function("window.rcj && rcj.dialog")
    expect(page.locator("[data-state-badge]")).to_have_text("Published")
    page.locator("[data-item-take-back]").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Unpublish Walk-in?")
    dialog.locator('[data-rcj="action"]').click()
    expect(page.locator("[data-state-badge]")).to_have_text("Not published")
    assert TeamEvent.objects.get(pk=ev.pk).is_draft
