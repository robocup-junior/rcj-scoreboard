"""P-C21: a click then a Shift-click on the calendar grid selects every item in the rectangle
between the two: the tables between them, the times between them."""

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
