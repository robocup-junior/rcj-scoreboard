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
    expect(page.get_by_text("Tick runs to change them.")).to_be_visible()
    expect(bar).to_be_hidden()

    _tick(page, "Team 0")
    expect(bar).to_be_visible()
    expect(bar.get_by_text("1 selected")).to_be_visible()
    expect(page.get_by_text("Tick runs to change them.")).to_be_hidden()
    for action in ("Assign judge", "Set status", "Delete"):
        expect(bar.get_by_role("button", name=action, exact=True)).to_be_visible()

    page.get_by_role("checkbox", name="Tick every run shown").check()
    expect(bar.get_by_text("2 selected")).to_be_visible()
    page.get_by_role("checkbox", name="Tick every run shown").uncheck()
    expect(bar).to_be_hidden()
    expect(page.get_by_text("Tick runs to change them.")).to_be_visible()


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

    bar.get_by_role("button", name="Assign judge").click()
    expect(bar.get_by_text("Pick a judge, or Nobody yet, to assign.")).to_be_visible()
    bar.get_by_role("button", name="Set status").click()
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

    page.get_by_label("Break between rounds (minutes)").fill("-5")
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
        "The break is a whole number of minutes, 0 or more.",
    ):
        expect(page.get_by_text(message)).to_be_visible()
    expect(page.locator("[data-plan-form]")).to_have_count(0)  # nothing was posted
