"""#586 on the Rescue Runs page: the runs list's filters are pick lists and apply on a pick."""

from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import _run_stage, _runs_url


def pick(page, list_id, label):
    """Pick ``label`` in the pick list ``#list_id``, opening its toggle first if it has one."""
    toggle = page.locator(f"[data-pl-popover]:has(#{list_id}) [data-pl-pop-btn]")
    if toggle.count() and not page.locator(f"#{list_id}").is_visible():
        toggle.click()
    page.locator(f"#{list_id}").get_by_label(label, exact=True).check()


def test_runs_round_filter_applies_on_pick(host_page, smoke):
    stage = _run_stage(smoke.tournament)
    r1 = RescueRoundFactory(stage=stage, name="R1")
    r2 = RescueRoundFactory(stage=stage, name="R2")
    RescueRunFactory(stage=stage, round=r1, team=TeamFactory(league=stage.league, name="Alpha"))
    RescueRunFactory(stage=stage, round=r2, team=TeamFactory(league=stage.league, name="Beta"))
    page = host_page
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    runs = page.get_by_role("table", name="Runs")
    expect(runs.get_by_text("Beta")).to_be_visible()

    pick(page, "runs-round", "R1")
    expect(runs.get_by_text("Beta")).to_have_count(0)
    expect(runs.get_by_text("Alpha")).to_be_visible()

    pick(page, "runs-round", "R2")  # a second round: both are listed
    expect(runs.get_by_text("Beta")).to_be_visible()
    expect(runs.get_by_text("Alpha")).to_be_visible()
