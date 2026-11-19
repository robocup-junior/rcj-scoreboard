"""The small calendar beside the calendar item page (round 2, #553): it follows the Day and
From-to as they are typed, and a drag there writes them back."""

import datetime
import json
import zoneinfo

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.locations import room
from core.models import TeamEvent


@pytest.fixture
def item(smoke):
    t = smoke.tournament
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tz)
    ev = TeamEvent.objects.create(
        tournament=t,
        name="Referee briefing",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    ev.fields.set([room(t, "Main hall")])
    ev.leagues.set([smoke.league])
    return ev


def test_typing_the_time_moves_the_item_in_the_small_calendar(host_page, smoke, item):
    page = host_page
    page.goto(
        reverse("tournament:team_event_edit", kwargs={"slug": smoke.tournament.slug, "pk": item.pk})
    )
    mini = page.locator(".cal2-mini")
    moving = mini.locator(".cal2-prop")
    expect(moving).to_contain_text("10:00-10:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("08:30\u201312:00")
    expect(mini.locator(".cal2-lh")).to_contain_text(["Main hall"])

    # From first: 14:00 is after To (10:30), so the page says so and Save does not send.
    page.locator("[data-item-from]").fill("14:00")
    error = page.locator("[data-when-error]")
    expect(error).to_have_text("From must be before To.")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(error).to_be_visible()
    assert "/edit/" in page.url
    item.refresh_from_db()
    assert item.starts_at.astimezone(zoneinfo.ZoneInfo(smoke.tournament.timezone)).hour == 10

    page.locator("[data-item-to]").fill("14:30")
    expect(error).to_be_hidden()
    expect(moving).to_contain_text("14:00-14:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("12:30\u201316:00")
    # What is typed is what Save would send, at once (no wait for the server).
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert items[0]["start"].endswith("T14:00") and items[0]["end"].endswith("T14:30")

    # A drag of 30 minutes down in the small calendar writes the new time back. Wait for the
    # warnings check first: its answer draws the item again.
    page.wait_for_timeout(500)  # the check waits 400 ms after the last keystroke
    page.wait_for_load_state("networkidle")
    moving.hover(position={"x": 10, "y": 5})
    box = moving.bounding_box()
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + 45, steps=6)  # 1.5 px a minute
    page.mouse.up()
    expect(page.locator("[data-item-from]")).to_have_value("14:30")
    expect(page.locator("[data-item-to]")).to_have_value("15:00")
