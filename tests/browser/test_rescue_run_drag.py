"""A run off the league grid (back-to-back runs: 9:12, 9:24) keeps its own minute when dragged."""

import datetime as dt
import zoneinfo

from playwright.sync_api import expect

from rescue.models import RescueRun
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _run_stage


def test_a_dragged_run_moves_in_steps_from_its_own_start(host_page, smoke):
    t = smoke.tournament
    t.day_starts_at, t.day_ends_at = dt.time(8), dt.time(18)
    t.save(update_fields=["day_starts_at", "day_ends_at"])
    stage = _run_stage(t)
    start = dt.datetime.combine(t.start_date, dt.time(9, 12), tzinfo=zoneinfo.ZoneInfo(t.timezone))
    run = RescueRunFactory(
        stage=stage, round=RescueRoundFactory(stage=stage, slot_minutes=12), start_time=start
    )
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(f"/t/{t.slug}/calendar/?view=calendar&day={t.start_date.isoformat()}")
    card = page.locator(".k-run", has_text="09:12")
    box = card.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 40, steps=8)
    page.mouse.up()
    expect(page.locator("body")).to_contain_text(f"Moved run {run.pk}")
    moved = RescueRun.objects.get(pk=run.pk).start_time
    assert moved > start and (moved - start) % dt.timedelta(minutes=5) == dt.timedelta(0)
