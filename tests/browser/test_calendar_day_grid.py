"""The calendar's day grid (#553 layout A): the filters in one row above the grid, column headers
grouped by location kind, cards that name their people (an empty seat is an amber "?"), and the
selection's actions only once something is selected. Then the day drop-down walks the days: with
Grid start empty, a day with no field open for the league draws its plain 15-minute lines instead of
guessing a start; a table marked closed on one day is shaded closed on that day only."""

import datetime as dt
import re
import zoneinfo

from playwright.sync_api import expect

from core.models import EventCategory, Field, TeamEvent
from core.tests.factories import FieldFactory
from soccer.models import FieldHoursDay
from soccer.tests.factories import FieldAvailabilityFactory
from tests.browser.picklist import pick


def at(tournament, hour, minute=0):
    return dt.datetime.combine(
        tournament.start_date, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def _line_step(page, date):
    """The distance in pixels between two neighbouring grid lines of ``date``."""
    body = page.locator(f'.cal2-dbody[data-day="{date.isoformat()}"]')
    expect(body).to_be_visible()
    tops = body.locator(".cal2-gl").evaluate_all("els => els.map((e) => parseFloat(e.style.top))")
    return tops[1] - tops[0]


def test_the_day_grid_layout_and_what_each_day_draws(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})  # the layout's target width
    t = smoke.tournament
    open_day, closed_day = t.start_date, t.start_date + dt.timedelta(days=1)
    interview_room = FieldFactory(
        tournament=t, name="Interview room 1", short_name="IR1", group=Field.Group.ROOM
    )
    category = EventCategory.objects.get(tournament=t, key="interview")
    category.needs = [{"role": "interviewer", "label": "Interviewer", "count": 1}]
    category.save(update_fields=["needs"])
    interview = TeamEvent.objects.create(
        tournament=t, name="Interview", kind="interview", starts_at=at(t, 10), ends_at=at(t, 10, 30)
    )
    interview.fields.set([interview_room])
    assert t.schedule_template.grid_anchor is None
    FieldAvailabilityFactory(
        field=smoke.matches[0].field, date=open_day, starts_at=dt.time(10), ends_at=dt.time(16)
    )
    table = FieldFactory(tournament=t, name="Table A")
    FieldHoursDay.objects.create(field=table, date=closed_day)

    page.goto(f"/t/{t.slug}/calendar/?day={open_day.isoformat()}")

    # Stage: the filters in one row of the filter card, above the grid.
    toolbar = page.locator('[role="toolbar"][aria-label="Calendar filters"]')
    tops = toolbar.locator(":scope > *").evaluate_all(
        "els => els.filter((e) => e.offsetParent).map((e) => Math.round(e.getBoundingClientRect().top))"
    )
    assert max(tops) - min(tops) <= 6, tops
    grid = page.locator("[data-calendar-host]")
    assert (
        toolbar.bounding_box()["y"] + toolbar.bounding_box()["height"] <= grid.bounding_box()["y"]
    )

    # Stage: the column headers are grouped: soccer fields, then rooms.
    expect(page.locator(".cal2-gh", has_text="Soccer fields")).to_be_visible()
    expect(page.locator(".cal2-gh", has_text="Rooms")).to_be_visible()

    # Stage: the interview sits in its room with an amber "?" for the missing interviewer.
    card = page.locator(f'.cal2-ev[data-key="event:{interview.pk}"]')
    expect(card.locator(".cal2-q")).to_have_text("?")
    expect(card).to_have_class(re.compile(r"\bshort\b"))

    # Stage: the selection's actions appear only once something is selected, and appearing moves
    # nothing: a double click on an item hits the same item twice.
    selbar = page.locator("[data-selbar]")
    expect(selbar).to_be_hidden()
    # Below the fold, click() would scroll first and move the card by itself.
    card.scroll_into_view_if_needed()
    before = card.bounding_box()["y"]
    card.click()
    expect(selbar).to_be_visible()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    assert card.bounding_box()["y"] == before
    card.click()  # a click on the only selected item unselects it
    expect(selbar).to_be_hidden()

    # Stage: the day with a field opening draws the league's slots; the other, the plain grid.
    def shaded_columns(day):
        """The x of each closed shading on ``day``, and the x of Table A's column."""
        xs = page.locator(f'.cal2-dbody[data-day="{day.isoformat()}"] .cal2-closed').evaluate_all(
            "els => els.map((e) => e.getBoundingClientRect().x)"
        )
        return xs, page.locator('.cal2-lh[title="Table A"]').bounding_box()

    xs, column = shaded_columns(open_day)  # a day with nothing set borrows nothing
    assert all(abs(x - column["x"]) >= 2 for x in xs), xs
    slot_step = _line_step(page, open_day)  # the league's slots from 10:00
    pick(page.locator("[data-day-select]"), value=closed_day.isoformat())
    plain_step = _line_step(page, closed_day)
    slot = t.schedule_template.default_match_duration.total_seconds() / 60
    assert slot != 15
    assert round(slot_step / plain_step * 15) == slot

    # Stage: the table marked closed on that day is shaded on it, over its own column.
    shading = page.locator(f'.cal2-dbody[data-day="{closed_day.isoformat()}"] .cal2-closed')
    expect(shading).to_have_count(1)
    xs, column = shaded_columns(closed_day)
    shade = shading.bounding_box()
    assert abs(shade["x"] - column["x"]) < 2
    assert abs(shade["width"] - column["width"]) < 2
