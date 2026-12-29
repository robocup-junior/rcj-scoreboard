"""The Rescue Runs page: the bulk bar shows only for ticked runs, "Set status" asks before it wipes
a result, and the forms say what is missing before they post."""

import re

from playwright.sync_api import expect

from core.setup import wizard
from core.tests.factories import TeamFactory, UserFactory
from rescue.models import RescueRun
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from rescue.tests.views_helpers import _run_stage, _runs_url
from tests.helpers import give_permission


def _stage_with_runs(smoke, *statuses):
    stage = _run_stage(smoke.tournament)
    for i, status in enumerate(statuses):
        extra = {"score": 55, "raw_score": 55, "time_seconds": 90} if status in ("scored",) else {}
        RescueRunFactory(
            stage=stage,
            status=status,
            team=TeamFactory(league=stage.league, name=f"Team {i}"),
            **extra,
        )
    return stage


def _tick(page, name):
    page.get_by_role("checkbox", name=f"Tick {name}").check()


def _pick_status(page, bar, label):
    """Pick ``label`` in the bar's status list, opening it first if it is closed."""
    if not page.locator("#bulk-status").is_visible():
        bar.locator("[data-pl-popover]:has(#bulk-status) [data-pl-pop-btn]").click()
    page.locator("#bulk-status").get_by_label(label, exact=True).check()
    page.keyboard.press("Escape")


def _filter_ten_times(page):
    """Toggle a filter ten times, each a swap (tab_swap.js); returns what is left after the second
    and after the tenth: the page's DOM nodes and listeners, and the replaced bars still alive."""
    cdp = page.context.new_cdp_session(page)
    page.evaluate("() => { window.oldBars = []; }")
    left = []
    for swap in range(1, 11):
        page.evaluate(
            """(swap) => {
                window.oldBars.push(new WeakRef(document.getElementById("runs-bulk")));
                // The new content's scripts run in order after it is on the page: wait for the last.
                document.addEventListener("content:swapped", (event) => {
                    const scripts = [...event.detail.root.querySelectorAll("script[src]")];
                    scripts.at(-1).addEventListener("load", () => { window.swapsDone = swap; });
                }, { once: true });
            }""",
            swap,
        )
        page.get_by_label("Without a judge only").click()
        page.wait_for_function("(swap) => window.swapsDone === swap", arg=swap)
        if swap in (2, 10):
            cdp.send("HeapProfiler.collectGarbage")
            counters = cdp.send("Memory.getDOMCounters")
            bars = page.evaluate("() => window.oldBars.filter((ref) => ref.deref()).length")
            left.append((counters["nodes"], counters["jsEventListeners"], bars))
    cdp.detach()
    return left


def test_the_bulk_bar_shows_for_ticked_runs_dims_its_buttons_and_asks_before_it_wipes(
    host_page, smoke
):
    stage = _stage_with_runs(smoke, "scored", "pending")
    give_permission(UserFactory(), smoke.tournament, "rescue.judge")
    wizard.enable(smoke.tournament)  # a filter change replaces the setup bar too (wizard.js)
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    bar = page.get_by_role("region", name="Actions for the ticked runs")
    second_row = page.locator("tbody tr").nth(1)
    # stage: the bar shows only while runs are ticked
    expect(page.get_by_text("Tick runs to change them.")).to_be_visible()
    expect(bar).to_be_hidden()
    page_top = "el => el.getBoundingClientRect().top + window.scrollY"
    top_before = second_row.evaluate(page_top)
    _tick(page, "Team 0")
    expect(bar).to_be_visible()
    expect(bar.get_by_text("1 selected")).to_be_visible()
    expect(page.get_by_text("Tick runs to change them.")).to_be_hidden()
    for action in ("Assign judge", "Set status", "Delete", "Unselect all"):
        expect(bar.get_by_role("button", name=action, exact=True)).to_be_visible()
    # The bar sits under the table: ticking moves no row.
    assert second_row.evaluate(page_top) == top_before
    page.get_by_role("checkbox", name="Tick every run shown").check()
    expect(bar.get_by_text("2 selected")).to_be_visible()
    bar.get_by_role("button", name="Unselect all").click()
    expect(bar).to_be_hidden()
    expect(page.get_by_role("checkbox", name="Tick every run shown")).to_be_focused()
    expect(page.get_by_text("Tick runs to change them.")).to_be_visible()
    # stage: the apply buttons are dimmed until their field has a value
    _tick(page, "Team 0")
    assign = bar.get_by_role("button", name="Assign judge")
    set_status = bar.get_by_role("button", name="Set status")
    delete = bar.get_by_role("button", name="Delete", exact=True)
    expect(assign).to_have_attribute("aria-disabled", "true")
    expect(set_status).to_have_attribute("aria-disabled", "true")
    assert delete.get_attribute("aria-disabled") is None  # Delete is never dimmed
    # stage: the bar says what is missing before it posts (aria-disabled, not disabled: clickable)
    assign.click(force=True)
    expect(bar.get_by_text("Pick a judge, or Nobody yet, to assign.")).to_be_visible()
    set_status.click(force=True)
    expect(bar.get_by_text("Pick the status to set.")).to_be_visible()
    assert RescueRun.objects.filter(status="scored").count() == 1
    assert RescueRun.objects.filter(status="pending").count() == 1
    _pick_status(page, bar, "No show")
    expect(set_status).to_have_attribute("aria-disabled", "false")
    expect(assign).to_have_attribute("aria-disabled", "true")
    # stage: filtering again and again lets go of the replaced bars and adds no listeners
    (nodes, listeners, _), (nodes_after, listeners_after, old_bars) = _filter_ten_times(page)
    # The first one stays (rcj-behaviors.js holds the table the page loaded with), the last one may.
    assert old_bars <= 2
    assert listeners_after - listeners < 8  # fewer than one for each of the eight swaps between
    assert nodes_after < nodes * 1.1
    # stage: set status asks in red with the count before it clears a result, once, also after swaps
    page.get_by_role("checkbox", name="Tick every run shown").check()
    _pick_status(page, bar, "Not started")
    set_status.click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text("clears the score, time and judge sheet of 1 run")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    assert RescueRun.objects.filter(status="scored", score=55).count() == 1
    set_status.click()
    page.locator("dialog[open]").get_by_role("button", name="Clear and set").click()
    expect(page.get_by_text("1 run set to Not started")).to_be_visible()
    assert not RescueRun.objects.filter(status="scored").exists()
    assert RescueRun.objects.filter(score=0, time_seconds=0).count() == 2


def test_the_forms_say_what_is_missing_before_they_post(host_page, smoke):
    t = smoke.tournament
    stage = _run_stage(t)
    RescueRoundFactory(stage=stage, name="R1")
    RescueMapFactory(stage=stage, name="Map 1")
    RescueFieldFactory(tournament=t, name="Line 1")
    TeamFactory(league=stage.league, name="Alpha")
    judges = [UserFactory() for _ in range(6)]  # 5 or more: the judge list has a search box
    for judge in judges:
        give_permission(judge, t, "rescue.judge")
    page = host_page
    page.goto(_runs_url(t, stage.league, stage))
    # stage: the generator
    preview = page.get_by_role("button", name="Preview", exact=True)
    page.get_by_label("Break / setup time between rounds (minutes)").fill("-5")
    page.get_by_label("First run").evaluate("el => { el.value = ''; }")
    for toggle_for in ("teams", "rounds", "fields_", "maps"):
        wrap = page.locator(f'[data-check-name="{toggle_for}"]')
        wrap.locator("[data-pl-pop-btn]").click()
        wrap.get_by_role("button", name="Clear").click()
        page.keyboard.press("Escape")
    preview.click()
    for message in (
        "Pick at least one team.",
        "Pick at least one round.",
        "Pick at least one field.",
        "Pick at least one map.",
        "Enter when the first run starts.",
        "Enter the break as a whole number of minutes, 0 or more.",
    ):
        expect(page.get_by_text(message)).to_be_visible()
    expect(page.locator("[data-plan-form]")).to_have_count(0)  # nothing was posted
    # stage: a search typed in the preview's judge list is not a judge, and the pick is posted
    page.goto(_runs_url(t, stage.league, stage))
    page.get_by_role("button", name="Preview", exact=True).click()
    cell = page.locator("td[data-slot-field]").first
    expect(cell).to_be_visible()
    cell.locator("[data-pl-pop-btn]").click()
    search = cell.locator("input[type=search]")
    search.fill("zzz")
    search.press("Tab")
    items = page.locator("[data-plan-form] [name=items]")
    assert "zzz" not in items.input_value()
    if not search.is_visible():  # Tab left the field and closed the panel
        cell.locator("[data-pl-pop-btn]").click()
    search.fill("")  # all judges listed again
    radio = cell.locator(f'input[type=radio][value="{judges[0].pk}"]')
    if not radio.is_visible():
        cell.locator("[data-pl-pop-btn]").click()
    radio.check()
    expect(items).to_have_value(re.compile(rf'"judge": ?"{judges[0].pk}"'))
    # The re-check request has answered, so none is running when the DB is cleared.
    expect(page.locator("[data-plan-status]")).to_contain_text("Checked")
    # stage: picks made while a check runs wait for it, then the newest state is checked once
    held, sent = [], []

    def probe(route):
        if route.request.method != "POST":
            return route.continue_()
        sent.append(route.request.post_data)
        return held.append(route) if len(sent) == 1 else route.continue_()

    page.route("**/*", probe)
    cell.locator("input[type=radio]").evaluate_all(
        "radios => radios.filter((r) => r.value).slice(0, 4).forEach((r) => r.click())"
    )
    last = items.input_value()
    expect(page.locator("[data-plan-status]")).to_have_text("Checking…")
    page.wait_for_timeout(300)  # a request sent for each pick would have gone out by now
    assert len(sent) == 1
    held[0].continue_()
    expect(page.locator("[data-plan-status]")).to_contain_text("Checked")
    assert len(sent) == 2
    assert last in sent[1]
    # stage: a check that gets no answer is given up, and the next change is checked again
    sent.clear()
    page.evaluate(
        "() => { const real = AbortSignal.timeout; AbortSignal.timeout = () => real.call(AbortSignal, 200); window.realTimeout = real; }"
    )
    picks = cell.locator("input[type=radio]")
    picks.nth(1).evaluate("r => r.click()")
    expect(page.locator("[data-plan-status]")).to_contain_text("could not be run")
    page.evaluate("() => { AbortSignal.timeout = window.realTimeout; }")
    picks.nth(2).evaluate("r => r.click()")
    expect(page.locator("[data-plan-status]")).to_contain_text("Checked")
    page.unroute("**/*")
