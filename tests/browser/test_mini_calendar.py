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
    expect(mini.locator("[data-mini-caption]")).to_contain_text("08:30–12:00")
    expect(mini.locator(".cal2-lh")).to_contain_text(["Main hall"])

    page.locator("[data-item-to]").fill("14:30")
    page.locator("[data-item-from]").fill("14:00")
    expect(moving).to_contain_text("14:00-14:30")
    expect(mini.locator("[data-mini-caption]")).to_contain_text("12:30–16:00")
    items = json.loads(page.locator('[name="items_json"]').input_value())
    assert items[0]["start"].endswith("T14:00") and items[0]["end"].endswith("T14:30")

    # A drag of 30 minutes down in the small calendar writes the new time back.
    box = moving.bounding_box()
    page.mouse.move(box["x"] + 10, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 5 + 45, steps=6)  # 1.5 px a minute
    page.mouse.up()
    expect(page.locator("[data-item-from]")).to_have_value("14:30")
    expect(page.locator("[data-item-to]")).to_have_value("15:00")
