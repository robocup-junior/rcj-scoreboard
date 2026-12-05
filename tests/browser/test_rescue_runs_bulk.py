"""The Rescue Runs page: the bulk bar shows only for ticked runs, "Set status" asks before it wipes
a result, and the forms say what is missing before they post."""

from playwright.sync_api import expect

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


def test_the_bulk_bar_shows_only_while_runs_are_ticked(host_page, smoke):
    stage = _stage_with_runs(smoke, "pending", "pending")
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    bar = page.get_by_role("region", name="Actions for the ticked runs")
    second_row = page.locator("tbody tr").nth(1)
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


def test_the_apply_buttons_are_dimmed_until_their_field_has_a_value(host_page, smoke):
    stage = _stage_with_runs(smoke, "pending")
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    _tick(page, "Team 0")
    bar = page.get_by_role("region", name="Actions for the ticked runs")
    assign = bar.get_by_role("button", name="Assign judge")
    set_status = bar.get_by_role("button", name="Set status")
    delete = bar.get_by_role("button", name="Delete", exact=True)
    expect(assign).to_have_attribute("aria-disabled", "true")
    expect(set_status).to_have_attribute("aria-disabled", "true")
    assert delete.get_attribute("aria-disabled") is None  # Delete is never dimmed
    # Every control of the bar is as tall as the pick lists (36 px).
    heights = {round(b.bounding_box()["height"]) for b in (assign, set_status, delete)}
    assert heights == {36}

    bar.locator("[data-pl-popover]:has(#bulk-status) [data-pl-pop-btn]").click()
    page.locator("#bulk-status").get_by_label("No show", exact=True).check()
    expect(set_status).to_have_attribute("aria-disabled", "false")
    expect(assign).to_have_attribute("aria-disabled", "true")


def test_set_status_asks_in_red_with_the_count_before_it_clears_a_result(host_page, smoke):
    stage = _stage_with_runs(smoke, "scored", "pending")
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    page.get_by_role("checkbox", name="Tick every run shown").check()
    bar = page.get_by_role("region", name="Actions for the ticked runs")
    bar.locator("[data-pl-popover]:has(#bulk-status) [data-pl-pop-btn]").click()
    page.locator("#bulk-status").get_by_label("Not started", exact=True).check()
    bar.get_by_role("button", name="Set status").click()

    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text("clears the score, time and judge sheet of 1 run")
    dialog.get_by_role("button", name="Cancel").click()
    assert RescueRun.objects.filter(status="scored", score=55).count() == 1

    bar.get_by_role("button", name="Set status").click()
    page.locator("dialog[open]").get_by_role("button", name="Clear and set").click()
    expect(page.get_by_text("1 run set to Not started")).to_be_visible()
    assert not RescueRun.objects.filter(status="scored").exists()
    assert RescueRun.objects.filter(score=0, time_seconds=0).count() == 2


def test_set_status_to_a_state_that_wipes_nothing_does_not_ask(host_page, smoke):
    stage = _stage_with_runs(smoke, "pending")
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    _tick(page, "Team 0")
    bar = page.get_by_role("region", name="Actions for the ticked runs")
    bar.locator("[data-pl-popover]:has(#bulk-status) [data-pl-pop-btn]").click()
    page.locator("#bulk-status").get_by_label("No show", exact=True).check()
    bar.get_by_role("button", name="Set status").click()
    expect(page.get_by_text("1 run set to No show")).to_be_visible()


def test_the_bulk_bar_says_what_is_missing_before_it_posts(host_page, smoke):
    stage = _stage_with_runs(smoke, "pending")
    give_permission(UserFactory(), smoke.tournament, "rescue.judge")
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    _tick(page, "Team 0")
    bar = page.get_by_role("region", name="Actions for the ticked runs")

    # aria-disabled, not disabled: still clickable, and says what is missing
    bar.get_by_role("button", name="Assign judge").click(force=True)
    expect(bar.get_by_text("Pick a judge, or Nobody yet, to assign.")).to_be_visible()
    bar.get_by_role("button", name="Set status").click(force=True)
    expect(bar.get_by_text("Pick the status to set.")).to_be_visible()
    assert RescueRun.objects.filter(status="pending").count() == 1


def test_the_generator_says_what_is_missing_before_it_posts(host_page, smoke):
    t = smoke.tournament
    stage = _run_stage(t)
    RescueRoundFactory(stage=stage, name="R1")
    RescueMapFactory(stage=stage, name="Map 1")
    RescueFieldFactory(tournament=t, name="Line 1")
    TeamFactory(league=stage.league, name="Alpha")
    page = host_page
    page.goto(_runs_url(t, stage.league, stage))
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


def test_add_rounds_says_when_a_number_is_out_of_range_before_it_posts(host_page, smoke):
    stage = _run_stage(smoke.tournament)
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    page.locator("#id_count").fill("25")
    page.get_by_label("Run length (minutes)").fill("500")
    page.get_by_role("button", name="Add rounds").click()
    expect(
        page.get_by_text("Add 1 to 20 rounds: enter a whole number in that range.")
    ).to_be_visible()
    expect(
        page.get_by_text("Enter the run length as a whole number of minutes, 1 to 480.")
    ).to_be_visible()
    assert not stage.rescue_rounds.exists()


def test_a_round_row_says_when_its_name_is_empty_before_it_posts(host_page, smoke):
    stage = _run_stage(smoke.tournament)
    round_ = RescueRoundFactory(stage=stage, name="R1")
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    page.get_by_label("Name of R1").fill("")
    page.get_by_role("button", name="Save").first.click()
    expect(page.get_by_text("Enter the round's name.")).to_be_visible()
    round_.refresh_from_db()
    assert round_.name == "R1"
