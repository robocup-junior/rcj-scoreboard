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
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_viewport_size({"width": 1600, "height": 1000})
    page.goto(f"/t/{t.slug}/calendar/?view=calendar&day={t.start_date.isoformat()}")
    page.wait_for_load_state("networkidle")
    card = page.locator(".k-run", has_text="09:12")
    expect(card).to_be_visible()
    card.scroll_into_view_if_needed()
    card.hover()  # the grid is laid out and the pointer is on the card before the press
    box = card.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    with page.expect_response(
        lambda r: r.request.method == "POST" and "/calendar/move/" in r.url
    ) as moved:
        page.mouse.down()
        page.mouse.move(x, y + 40, steps=8)
        page.mouse.up()
    response = moved.value
    assert response.ok, (response.status, response.text()[:500], errors)

    new_start = RescueRun.objects.get(pk=run.pk).start_time
    assert new_start > start and (new_start - start) % dt.timedelta(minutes=5) == dt.timedelta(0)
    assert not errors
