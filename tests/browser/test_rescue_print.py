"""Rescue schedule and score sheet layouts for printing."""

from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from rescue.run_page import run_url
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.views_helpers import _run_stage, _runs_url


def test_print_keeps_the_number_and_replaces_the_editor_with_a_score_sheet(host_page, smoke):
    """Only print media hides the planning tools and lays out the sheet for paper."""
    stage = _run_stage(smoke.tournament)
    run = RescueRunFactory(
        stage=stage,
        field=RescueFieldFactory(tournament=smoke.tournament),
        team=TeamFactory(league=stage.league),
    )
    page = host_page
    page.set_viewport_size({"width": 700, "height": 1010})
    page.emulate_media(media="print")
    page.goto(_runs_url(smoke.tournament, stage.league, stage))
    expect(page.locator("#schedule")).to_be_hidden()
    expect(page.locator("#runs td[data-label=Run]")).to_have_text(str(run.number))
    assert page.locator("#runs .table-wrap").evaluate("el => el.scrollWidth <= el.clientWidth")

    page.goto(run_url(run))
    expect(page.locator("#run-form")).to_be_hidden()
    sheet = page.locator(".run-sheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator("h2")).to_contain_text(str(run.number))
    assert sheet.bounding_box()["height"] < 1010
