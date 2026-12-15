"""With Grid start empty, a day with no field open for the league has nothing to start the slot
grid from: the calendar draws its plain 15-minute lines that day instead of guessing a start."""

import datetime as dt

from playwright.sync_api import expect

from soccer.tests.factories import FieldAvailabilityFactory
from tests.browser.picklist import pick


def _line_step(page, date):
    """The distance in pixels between two neighbouring grid lines of ``date``."""
    body = page.locator(f'.cal2-dbody[data-day="{date.isoformat()}"]')
    expect(body).to_be_visible()
    tops = body.locator(".cal2-gl").evaluate_all("els => els.map((e) => parseFloat(e.style.top))")
    return tops[1] - tops[0]


def test_a_day_without_a_field_opening_gets_the_plain_grid(host_page, smoke):
    page = host_page
    t = smoke.tournament
    assert t.schedule_template.grid_anchor is None
    open_day, closed_day = t.start_date, t.start_date + dt.timedelta(days=1)
    FieldAvailabilityFactory(
        field=smoke.matches[0].field,
        date=open_day,
        starts_at=dt.time(10),
        ends_at=dt.time(16),
    )
    page.goto(f"/t/{t.slug}/calendar/")

    pick(page.locator("[data-day-select]"), value=open_day.isoformat())
    slot_step = _line_step(page, open_day)  # the league's slots from 10:00
    pick(page.locator("[data-day-select]"), value=closed_day.isoformat())
    plain_step = _line_step(page, closed_day)
    slot = t.schedule_template.default_match_duration.total_seconds() / 60
    assert slot != 15
    assert round(slot_step / plain_step * 15) == slot
