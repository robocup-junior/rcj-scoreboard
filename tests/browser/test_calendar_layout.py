"""Layout A (#553): the filters in one row above the grid, column headers grouped by location kind,
cards that name their people (an empty seat is an amber "?"), and the selection's actions only
once something is selected."""

import datetime as dt
import re
import zoneinfo

from playwright.sync_api import expect

from core.models import EventCategory, Field, TeamEvent
from core.tests.factories import FieldFactory


def at(tournament, hour, minute=0):
    return dt.datetime.combine(
        tournament.start_date, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


def test_layout_a_toolbar_groups_cards_and_selection(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})  # the layout's target width
    t = smoke.tournament
    room = FieldFactory(
        tournament=t, name="Interview room 1", short_name="IR1", group=Field.Group.ROOM
    )
    category = EventCategory.objects.get(tournament=t, key="interview")
    category.needs = [{"role": "interviewer", "label": "Interviewer", "count": 1}]
    category.save(update_fields=["needs"])
    interview = TeamEvent.objects.create(
        tournament=t, name="Interview", kind="interview", starts_at=at(t, 10), ends_at=at(t, 10, 30)
    )
    interview.fields.set([room])

    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")

    # The filters in one row of the filter card, above the grid.
    toolbar = page.locator('[role="toolbar"][aria-label="Calendar filters"]')
    tops = toolbar.locator(":scope > *").evaluate_all(
        "els => els.filter((e) => e.offsetParent).map((e) => Math.round(e.getBoundingClientRect().top))"
    )
    assert max(tops) - min(tops) <= 6, tops
    grid = page.locator("[data-calendar-host]")
    assert (
        toolbar.bounding_box()["y"] + toolbar.bounding_box()["height"] <= grid.bounding_box()["y"]
    )

    # The column headers are grouped: soccer fields, then rooms.
    expect(page.locator(".cal2-gh", has_text="Soccer fields")).to_be_visible()
    expect(page.locator(".cal2-gh", has_text="Rooms")).to_be_visible()

    # The interview sits in its room with an amber "?" for the missing interviewer.
    card = page.locator(f'.cal2-ev[data-key="event:{interview.pk}"]')
    expect(card.locator(".cal2-q")).to_have_text("?")
    expect(card).to_have_class(re.compile(r"\bshort\b"))

    # The selection's actions appear only once something is selected, and appearing moves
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
