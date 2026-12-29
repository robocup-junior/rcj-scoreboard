"""Selecting on the calendar grid and shifting the selection. P-C21: a click then a Shift-click
selects every item in the rectangle between the two: the tables between them, the times between
them. CA-034..036: a click selects one (or unselects the only one), Ctrl-click adds or removes, one
Select all toggle. Then the Shift dialog previews on the grid (also across midnight and by Team),
Cancel leaves everything and Apply moves the matches."""

import datetime as dt
import re
import zoneinfo

import pytest
from playwright.sync_api import expect

from core.models import TeamEvent
from core.tests.factories import FieldFactory, LeagueFactory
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


def _select_and_preview(page, a, b, minutes):
    card(page, a).first.click()
    card(page, b).first.click(modifiers=["Control"])
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    page.locator("[data-shift-btn]").click()
    expect(page.locator("#cal2-shift")).to_be_visible()
    page.locator("[data-shift-minutes]").fill(str(minutes))
    page.locator("[data-shift-go]").click()
    expect(page.locator("[data-shift-bar]")).to_be_visible()


def card(page, item):
    kind = "event" if isinstance(item, TeamEvent) else "match"
    return page.locator(f'[data-key="{kind}:{item.pk}"]')


def selected(page):
    return set(page.locator(".cal2-m.sel").evaluate_all("els => els.map((e) => e.dataset.key)"))


@pytest.mark.console_errors_ok("the shift of published matches asks first: the question is a 409")
def test_selecting_on_the_grid_by_shift_ctrl_and_the_select_all_toggle_then_shifting_it(
    host_page, smoke, tables
):
    """One day of the grid, in stages: the Shift rectangle, click and Ctrl click, the one Select
    all toggle (also when the filters hide what was selected), then the Shift dialog."""
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    t = smoke.tournament
    a = place(smoke, tables["A"], 0, 9)  # one corner
    b = place(smoke, tables["B"], 0, 10)  # inside
    c = place(smoke, tables["C"], 0, 11)  # inside
    d = place(smoke, tables["D"], 0, 11)  # the other corner
    # Show by Team draws only the first 12 teams by name: keep a's and b's among them, whatever
    # number the factory sequence is at.
    for n, team in enumerate((a.home_team, a.away_team, b.home_team, b.away_team)):
        team.name = f"Aces {n}"
        team.save()
    late = place(smoke, tables["C"], 0, 11, 30)  # starts as the rectangle ends
    early = place(smoke, tables["B"], 0, 8)  # ends before it starts
    lane = TeamEvent.objects.create(  # the Calendar items lane, left of Table A
        tournament=t, name="Coffee", starts_at=at(t, 0, 10), ends_at=at(t, 0, 10, 30)
    )
    lane.leagues.set([smoke.league])
    other = LeagueFactory(tournament=t, abbrev="OTH", name="Other League")
    page.goto(f"/t/{t.slug}/calendar/?day={t.start_date.isoformat()}")
    page.evaluate("window.__noReload = 1")
    count = page.locator("[data-sel-count]")

    # Stage P-C21: Shift-click selects the tables and times between two matches.
    card(page, a).click()
    expect(count).to_have_text("1 selected")
    card(page, d).click(modifiers=["Shift"])
    expect(count).to_have_text("4 selected")
    assert selected(page) == {f"match:{m.pk}" for m in (a, b, c, d)}
    for outside in (late, early, lane):
        expect(card(page, outside)).not_to_have_class(SELECTED)

    # Stage CA-034/035: a click selects one (or unselects the only one), Ctrl-click adds or removes.
    card(page, a).click()
    expect(count).to_have_text("1 selected")
    # The match panel names the match's time and field.
    where = page.locator("[data-match-panel] [data-mp-where]")
    expect(where).to_contain_text("09:00")
    expect(where).to_contain_text("Table A")
    # The panel's length box: Enter saves 60, an empty box goes back to the league's length.
    box = page.locator("[data-match-panel] [data-mp-length]")
    expect(box).to_have_value("30")
    box.fill("60")
    box.press("Enter")
    expect(page.locator("[data-toast]")).to_contain_text("takes 60 min")
    a.refresh_from_db()
    assert a.duration == dt.timedelta(minutes=60)
    # The calendar reloads after the save; the box shows the match's own length once it has.
    page.wait_for_function(
        f"RCJCalendar.data().matches.some((m) => m.id === {a.pk} && m.dur === 60)"
    )
    expect(box).to_have_value("60")
    box.fill("")
    box.press("Enter")
    expect(page.locator("[data-toast]")).to_contain_text("league slot length")
    a.refresh_from_db()
    assert a.duration is None
    page.wait_for_function(
        f"RCJCalendar.data().matches.some((m) => m.id === {a.pk} && !m.ownLength)"
    )
    expect(box).to_have_value("")  # follows the league's slot length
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

    # Stage: ticking another league and hiding the rest hides the grid's cards in place.
    summary = page.locator("[data-league-summary]")
    summary.click()
    page.locator(f'#cal2-leagues input[value="{other.pk}"]').check()
    page.locator("[data-league-others]").check()
    expect(card(page, b)).to_be_hidden()
    expect(summary).to_have_text("Leagues: OTH")
    expect(page).to_have_url(re.compile(rf"hide=l%3A{smoke.league.pk}"))
    assert page.evaluate("window.__noReload") == 1
    page.locator("[data-clear-filters]").click()
    expect(card(page, b)).to_be_visible()
    summary.click()  # close the drop-down

    # Stage: the Shift dialog previews on the grid; Cancel leaves everything.
    ghosts = page.locator(".cal2-shiftghost")
    _select_and_preview(page, a, b, 30)
    expect(ghosts).to_have_count(2)
    assert {g[:5] for g in ghosts.all_text_contents()} == {"09:30", "10:30"}
    # Loading the list's rows (the first switch to the list) keeps the preview.
    page.locator('[data-view-btn="list"]').click()
    expect(page.locator(f'[data-item="match:{a.pk}"]')).to_be_visible()
    page.locator('[data-view-btn="calendar"]').click()
    expect(ghosts).to_have_count(2)
    page.locator("[data-shift-cancel]").click()
    expect(ghosts).to_have_count(0)
    expect(page.locator("[data-shift-bar]")).to_be_hidden()
    for match in (a, b):
        match.refresh_from_db()
        assert match.scheduled_start == at(t, 0, 9 if match is a else 10)

    # Stage: Apply sends the same request as a drag of the selection and moves the matches.
    _select_and_preview(page, a, b, 30)
    page.locator("[data-shift-apply]").click()
    dialog = page.locator(".rcj-dialog")  # published matches ask first
    expect(dialog).to_contain_text("Move 2 matches")
    dialog.get_by_role("checkbox").check()
    with page.expect_response(lambda r: r.request.method == "POST" and r.status == 200):
        dialog.locator('[data-rcj="action"]').click()
    for match in (a, b):
        match.refresh_from_db()
        assert match.scheduled_start == at(t, 0, 9, 30) + dt.timedelta(
            minutes=0 if match is a else 60
        )
    # The calendar re-reads after Apply. A shift previewed on the old data is stale (409, no bar).
    page.wait_for_function(
        "(ids) => ids.every((id) => RCJCalendar.data().matches.some("
        "(m) => m.id === id && m.version >= 1))",
        arg=[a.pk, b.pk],
    )

    # Stage: a shift across midnight previews on the next day, where Apply saves the match: a day
    # later, at the same time.
    pick(page.locator("[data-day-select]"), value="tour")
    _select_and_preview(page, a, b, 24 * 60)
    next_day = (t.start_date + dt.timedelta(days=1)).isoformat()
    next_ghosts = page.locator(f'.cal2-dbody[data-day="{next_day}"] .cal2-shiftghost')
    expect(next_ghosts).to_have_count(2)
    assert {g[:5] for g in next_ghosts.all_text_contents()} == {"09:30", "10:30"}
    first_day = page.locator(f'.cal2-dbody[data-day="{t.start_date.isoformat()}"] .cal2-shiftghost')
    expect(first_day).to_have_count(0)
    page.locator("[data-shift-cancel]").click()

    # Stage: in Show by Team each team's copy of a match gets its outline.
    pick(page.locator("[data-by-select]"), value="team")
    expect(page).to_have_url(re.compile(r"by=team"))
    assert page.evaluate("window.__noReload") == 1
    _select_and_preview(page, a, b, 30)
    cards = page.locator(
        f'.cal2-card[data-key="match:{a.pk}"], .cal2-card[data-key="match:{b.pk}"]'
    )
    expect(ghosts).to_have_count(cards.count())
    assert cards.count() >= 2
    assert {"10:00", "11:00"} <= {g[:5] for g in ghosts.all_text_contents()}
    page.locator("[data-shift-cancel]").click()
    # By Team the columns are teams; the panel still names the match's field.
    card(page, a).first.click()
    expect(page.locator("[data-match-panel] [data-mp-where]")).to_contain_text("Table A")


def test_shift_click_across_two_days_in_the_whole_tournament_view(host_page, smoke, tables):
    page = host_page
    t = smoke.tournament
    x = place(smoke, tables["B"], 0, 10)  # day 1, Table B
    y = place(smoke, tables["A"], 1, 10)  # day 2, Table A
    right = place(smoke, tables["B"], 1, 10)  # day 2, right of y: outside
    left = place(smoke, tables["A"], 0, 10)  # day 1, left of x: outside
    page.goto(f"/t/{t.slug}/calendar/")
    pick(page.locator("[data-day-select]"), value="tour")

    card(page, x).click()
    card(page, y).click(modifiers=["Shift"])
    expect(page.locator("[data-sel-count]")).to_have_text("2 selected")
    assert selected(page) == {f"match:{x.pk}", f"match:{y.pk}"}
    for outside in (right, left):
        expect(card(page, outside)).not_to_have_class(SELECTED)
