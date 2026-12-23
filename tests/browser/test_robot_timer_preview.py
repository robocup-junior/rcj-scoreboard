"""Offline team timer proposal for #659. No match feed or server data."""

from pathlib import Path

PREVIEW = Path(__file__).resolve().parents[2] / "docs/redesign-mockups/robot-timers.html"


def test_sample_stops_expire_independently_after_a_delayed_tick(page):
    """Run the UI in Chromium to exercise delayed JS callbacks and visible timers."""
    page.clock.install(time="2026-01-01T10:00:00Z")
    page.clock.pause_at("2026-01-01T10:00:01Z")
    page.goto(PREVIEW.as_uri())
    timers = page.get_by_role("timer")
    page.get_by_role("button", name="Stop Robot 1").click()
    page.clock.run_for(1000)
    assert timers.all_text_contents() == ["00:14"]

    # A sleeping tab wakes up with a single tick, regardless of the elapsed time.
    page.clock.fast_forward(9000)
    page.get_by_role("button", name="Stop Robot 2").click()
    assert timers.all_text_contents() == ["00:05", "00:15"]
    assert page.locator('[data-state="soon"]').count() == 1
    page.clock.fast_forward(5750)
    assert timers.all_text_contents() == ["00:00", "00:10"]
    assert page.locator('[data-state="expired"]').count() == 1

    page.get_by_role("button", name="Resume Robot 1").click()
    assert timers.all_text_contents() == ["00:10"]
    page.get_by_role("button", name="Reset preview").click()
    page.clock.fast_forward(20000)
    assert timers.count() == 0
