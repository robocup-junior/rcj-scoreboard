"""Selecting on the calendar grid. P-C21: a click then a Shift-click selects every item in the
rectangle between the two: the tables between them, the times between them. CA-034..036: a click
selects one (or unselects the only one), Ctrl-click adds or removes, one Select all toggle, and the
Ctrl/Cmd note by the tools in every view."""

import datetime as dt
import re
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.models import TeamEvent
from core.tests.factories import FieldFactory
from soccer.tests.factories import MatchFactory
from tests.browser.picklist import pick

SELECTED = re.compile(r"\bsel\b")


def at(tournament, day, hour, minute=0):
    date = tournament.start_date + dt.timedelta(days=day)
    return dt.datetime.combine(
        date, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )


@pytest.fixture
def tables(smoke):
    return {c: FieldFactory(tournament=smoke.tournament, name=f"Table {c}") for c in "ABCD"}


def place(smoke, table, day, hour, minute=0):
    return MatchFactory(
        stage=smoke.stage,
        field=table,
        scheduled_start=at(smoke.tournament, day, hour, minute),
        duration=dt.timedelta(minutes=30),
    )


def card(page, item):
    kind = "event" if isinstance(item, TeamEvent) else "match"
    return page.locator(f'[data-key="{kind}:{item.pk}"]')


def selected(page):
    return set(page.locator(".cal2-m.sel").evaluate_all("els => els.map((e) => e.dataset.key)"))


@pytest.mark.parametrize(
    "anchor_first", [True, False], ids=["top_left_first", "bottom_right_first"]
)
def test_shift_click_selects_the_tables_and_times_between_two_matches(
    host_page, smoke, tables, anchor_first
):
    page = host_page
    t = smoke.tournament
    a = place(smoke, tables["A"], 0, 9)  # one corner
    b = place(smoke, tables["B"], 0, 10)  # inside
    c = place(smoke, tables["C"], 0, 11)  # inside
    d = place(smoke, tables["D"], 0, 11)  # the other corner
    late = place(smoke, tables["C"], 0, 11, 30)  # starts as the rectangle ends
    early = place(smoke, tables["B"], 0, 8)  # ends before it starts
    lane = TeamEvent.objects.create(  # the Calendar items lane, left of Table A
        tournament=t, name="Coffee", starts_at=at(t, 0, 10), ends_at=at(t, 0, 10, 30)
    )
    lane.leagues.set([smoke.league])
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")

    first, second = (a, d) if anchor_first else (d, a)
    card(page, first).click()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    card(page, second).click(modifiers=["Shift"])

    expect(page.locator("[data-sel-count]")).to_have_text("4 selected")
    assert selected(page) == {f"match:{m.pk}" for m in (a, b, c, d)}
    for outside in (late, early, lane):
        expect(card(page, outside)).not_to_have_class(SELECTED)


@pytest.mark.parametrize("anchor_first", [True, False], ids=["day_one_first", "day_two_first"])
def test_shift_click_across_two_days_in_the_whole_tournament_view(
    host_page, smoke, tables, anchor_first
):
    page = host_page
    t = smoke.tournament
    x = place(smoke, tables["B"], 0, 10)  # day 1, Table B
    y = place(smoke, tables["A"], 1, 10)  # day 2, Table A
    right = place(smoke, tables["B"], 1, 10)  # day 2, right of y: outside
    left = place(smoke, tables["A"], 0, 10)  # day 1, left of x: outside
    page.goto(f"/t/{t.slug}/calendar/")
    pick(page.locator("[data-day-select]"), value="tour")

    first, second = (x, y) if anchor_first else (y, x)
    card(page, first).click()
    card(page, second).click(modifiers=["Shift"])

    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    assert selected(page) == {f"match:{x.pk}", f"match:{y.pk}"}
    for outside in (right, left):
        expect(card(page, outside)).not_to_have_class(SELECTED)


def test_a_click_selects_one_and_unselects_the_only_one_ctrl_click_adds_or_removes(
    host_page, smoke, tables
):
    page = host_page
    t = smoke.tournament
    a = place(smoke, tables["A"], 0, 9)
    b = place(smoke, tables["B"], 0, 9)
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")
    count = page.locator("[data-sel-count]")

    card(page, a).click()
    expect(count).to_have_text("1 selected")
    card(page, b).click(modifiers=["Control"])
    expect(count).to_have_text("2 selected")
    card(page, b).click(modifiers=["Control"])
    expect(count).to_have_text("1 selected")
    assert selected(page) == {f"match:{a.pk}"}
    card(page, b).click(modifiers=["Control"])
    card(page, b).click()  # a plain click keeps only this one
    expect(count).to_have_text("1 selected")
    assert selected(page) == {f"match:{b.pk}"}

    card(page, b).click()  # the only selected item: unselected
    expect(count).to_have_text("Nothing selected")
    expect(card(page, b)).not_to_have_class(SELECTED)
    expect(page.locator("[data-selbar]")).to_be_hidden()


def test_one_button_toggles_select_all_and_unselect_all(host_page, smoke, tables):
    page = host_page
    t = smoke.tournament
    a = place(smoke, tables["A"], 0, 9)
    b = place(smoke, tables["B"], 0, 10)
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")
    toggle = page.locator("[data-select-all]")
    expect(toggle).to_have_text("Select all")

    card(page, a).click()  # only some selected: it still selects all
    expect(toggle).to_have_text("Select all")
    toggle.click()
    expect(toggle).to_have_text("Unselect all")
    assert {f"match:{a.pk}", f"match:{b.pk}"} <= selected(page)
    expect(page.get_by_role("button", name="Unselect all")).to_have_count(1)

    toggle.click()
    expect(page.locator("[data-sel-count]")).to_have_text("Nothing selected")
    expect(toggle).to_have_text("Select all")
    assert selected(page) == set()


def test_the_toggle_unselects_what_the_filters_hide(host_page, smoke, tables):
    """With the Changed chip greying every item, nothing can be selected, but the selection
    made before stays: the toggle reads Unselect all and clears it."""
    page = host_page
    t = smoke.tournament
    a = place(smoke, tables["A"], 0, 9)  # no change waits: greyed by the Changed chip
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")
    card(page, a).click()
    expect(page.locator("[data-sel-count]")).to_have_text("1 selected")
    page.locator('[data-pub-chip="changed"]').click()
    toggle = page.locator("[data-select-all]")
    expect(toggle).to_have_text("Unselect all")
    toggle.click()
    expect(page.locator("[data-sel-count]")).to_have_text("Nothing selected")
    expect(toggle).to_have_text("Select all")


def test_the_ctrl_cmd_note_shows_by_the_tools_in_every_view(host_page, smoke, tables):
    page = host_page
    t = smoke.tournament
    place(smoke, tables["A"], 0, 9)
    note = page.locator(".cal2-tools").get_by_text(
        "Hold Ctrl or Cmd and click to select or unselect calendar items."
    )
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")
    expect(note).to_be_visible()
    page.locator('[data-view-btn="list"]').click()
    expect(page.locator("[data-list-host]")).to_be_visible()
    expect(note).to_be_visible()
