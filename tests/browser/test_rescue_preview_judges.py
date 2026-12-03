"""The Preview's per-run Judge pick list: a search typed into it (5+ judges) is not a judge."""

import re

from playwright.sync_api import expect

from core.tests.factories import TeamFactory, UserFactory
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRoundFactory
from rescue.tests.views_helpers import _run_stage, _runs_url
from tests.helpers import give_permission


def test_a_search_typed_in_the_judge_list_does_not_set_the_judge(host_page, smoke):
    t = smoke.tournament
    stage = _run_stage(t)
    RescueRoundFactory(stage=stage, name="R1")
    RescueMapFactory(stage=stage, name="Map 1")
    RescueFieldFactory(tournament=t, name="Line 1")
    TeamFactory(league=stage.league, name="Alpha")
    judges = [UserFactory() for _ in range(6)]
    for judge in judges:
        give_permission(judge, t, "rescue.judge")
    page = host_page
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
    # The re-check request has answered, so none is running when the DB is flushed.
    expect(page.locator("[data-plan-status]")).to_contain_text("Checked")
