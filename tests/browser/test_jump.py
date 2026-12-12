"""One top-bar box handles both sports on a mixed tournament."""

from django.urls import reverse
from playwright.sync_api import expect

from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _judge_url, _run_stage


def test_jump_uses_the_popup_for_soccer_and_navigates_for_rescue(host_page, smoke):
    """The browser must distinguish the score popup from a full judge page."""
    stage = _run_stage(smoke.tournament, stage_type="simulation")
    run = RescueRunFactory(stage=stage, map=None)
    page = host_page
    page.goto(reverse("tournament:dashboard", args=[smoke.tournament.slug]))
    box = page.locator("[data-kbar-input]")
    box.fill(str(smoke.matches[0].number))
    box.press("Enter")
    expect(page.locator("#match-popup .mre-row")).to_be_visible()
    page.keyboard.press("Escape")
    box.fill(str(run.number))
    box.press("Enter")
    page.wait_for_url("**" + _judge_url(stage, run), timeout=5000)
