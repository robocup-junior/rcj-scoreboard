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


def test_selecting_on_the_grid_by_shift_ctrl_and_the_select_all_toggle(host_page, smoke, tables):
    """One day of the grid, four stages: the Shift rectangle (from either corner), click and Ctrl
    click, the one Select all toggle (also when the filters hide what was selected), and the
    Ctrl/Cmd note in the list view too."""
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
    count = page.locator("[data-sel-count]")

    # Stage P-C21: Shift-click selects the tables and times between two matches, from either corner.
    for first, second in ((a, d), (d, a)):
        card(page, first).click()
        expect(count).to_have_text("1 selected")
        card(page, second).click(modifiers=["Shift"])
        expect(count).to_have_text("4 selected")
        assert selected(page) == {f"match:{m.pk}" for m in (a, b, c, d)}
        for outside in (late, early, lane):
            expect(card(page, outside)).not_to_have_class(SELECTED)

    # Stage CA-034/035: a click selects one (or unselects the only one), Ctrl-click adds or removes.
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

    # Stage CA-036: one button toggles Select all and Unselect all.
    toggle = page.locator("[data-select-all]")
    expect(toggle).to_have_text("Select all")
    card(page, a).click()  # only some selected: it still selects all
    expect(toggle).to_have_text("Select all")
    toggle.click()
    expect(toggle).to_have_text("Unselect all")
    assert {f"match:{m.pk}" for m in (a, b, c, d)} <= selected(page)
    expect(page.get_by_role("button", name="Unselect all")).to_have_count(1)
    toggle.click()
    expect(count).to_have_text("Nothing selected")
    expect(toggle).to_have_text("Select all")
    assert selected(page) == set()

    # Stage: with the Changed chip greying every item nothing can be selected, but the selection
    # made before stays: the toggle reads Unselect all and clears it.
    card(page, a).click()  # no change waits: greyed by the Changed chip
    expect(count).to_have_text("1 selected")
    chip = page.locator('[data-pub-chip="changed"]')
    chip.click()
    expect(toggle).to_have_text("Unselect all")
    toggle.click()
    expect(count).to_have_text("Nothing selected")
    expect(toggle).to_have_text("Select all")
    chip.click()

    # Stage: the Ctrl/Cmd note shows by the tools in every view.
    note = page.locator(".cal2-tools").get_by_text(
        "Hold Ctrl or Cmd and click to select or unselect calendar items."
    )
    expect(note).to_be_visible()
    page.locator('[data-view-btn="list"]').click()
    expect(page.locator("[data-list-host]")).to_be_visible()
    expect(note).to_be_visible()


def test_shift_click_across_two_days_in_the_whole_tournament_view(host_page, smoke, tables):
    page = host_page
    t = smoke.tournament
    x = place(smoke, tables["B"], 0, 10)  # day 1, Table B
    y = place(smoke, tables["A"], 1, 10)  # day 2, Table A
    right = place(smoke, tables["B"], 1, 10)  # day 2, right of y: outside
    left = place(smoke, tables["A"], 0, 10)  # day 1, left of x: outside
    page.goto(f"/t/{t.slug}/calendar/")
    pick(page.locator("[data-day-select]"), value="tour")

    for first, second in ((x, y), (y, x)):
        card(page, first).click()
        card(page, second).click(modifiers=["Shift"])
        expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
        assert selected(page) == {f"match:{x.pk}", f"match:{y.pk}"}
        for outside in (right, left):
            expect(card(page, outside)).not_to_have_class(SELECTED)
