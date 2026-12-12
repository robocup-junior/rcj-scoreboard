"""A3: a saved block is replaced without losing neighbouring drafts or page position."""

import pytest
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from soccer.stages import series

pytestmark = pytest.mark.ledger("FE-02", "CA-09", "DW7-L10", "SET-1")


def test_ck_keepplace_01_02_stage_save_keeps_other_drafts_and_scroll(host_page, smoke, screenshot):
    other = LeagueFactory(tournament=smoke.tournament, abbrev="OTH", name="Other league")
    for league in (smoke.league, other):
        if not league.stages.exists():
            series.apply_series(league, [series.Row(name="Swiss", kind="swiss", rounds=3)])
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/stage-series/")
    page.wait_for_function("Boolean(window.rcj && rcj.form)")
    blocks = page.locator("form[data-stage-series]")
    assert blocks.count() == 2
    first, second = blocks.nth(0), blocks.nth(1)
    second.locator('input[name$=".name"]').first.fill("Unsaved neighbour")
    first.locator('input[name$=".name"]').first.fill("Saved title")
    save = first.get_by_role("button", name="Save", exact=True).filter(visible=True)
    save.scroll_into_view_if_needed()
    before = page.evaluate("scrollY")
    save.click()
    expect(first.locator('input[name$=".name"]').first).to_have_value("Saved title")
    page.wait_for_function("!document.querySelector('[data-rcj-pending]')")
    expect(second.locator('input[name$=".name"]').first).to_have_value("Unsaved neighbour")
    assert abs(page.evaluate("scrollY") - before) < 4
    expect(page.locator(".toast-stack")).to_contain_text("renamed")
    # The Swiss is saved without "This is the last round": a warning, shown as one (P05a).
    expect(page.locator(".toast-stack .alert-warning")).to_contain_text("no stage is ticked")
    screenshot("CK-KEEPPLACE-01")


def test_ck_keepplace_03_category_delete_stays_on_page(host_page, smoke):
    from core.team_events.models import EventCategory

    category = EventCategory.objects.create(
        tournament=smoke.tournament, key="custom", label="Custom"
    )
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/event-categories/")
    page.locator(f"#category-{category.key}").get_by_role("link", name="Delete").click()
    expect(page.locator(".rcj-dialog")).to_be_visible()
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    expect(page.locator(f"#category-{category.key}")).to_have_count(0)
    assert page.url.endswith("/event-categories/")


def test_ck_keepplace_04_save_can_ask_without_losing_the_posted_block(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/stage-series/")
    page.wait_for_function("Boolean(window.rcj && rcj.form)")
    page.evaluate("""() => {
      const realFetch = window.fetch;
      window.__formPosts = [];
      window.fetch = async (url, init) => {
        window.__formPosts.push(Object.fromEntries(init.body.entries()));
        if (window.__formPosts.length === 1) return new Response(JSON.stringify({
          needs_confirm: true, title: 'Replace the stages?', action: 'Replace', danger: true,
          warnings: [{kind: 'replace', level: 'red', text: 'Existing stages will be replaced.'}],
          confirm: {replace: true}
        }), {status: 409, headers: {'Content-Type': 'application/json'}});
        return realFetch(url, init);
      };
    }""")
    block = page.locator("form[data-stage-series]").first
    block.locator('input[name$=".name"]').first.fill("Confirmed title")
    block.get_by_role("button", name="Save", exact=True).filter(visible=True).click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Existing stages will be replaced.")
    expect(dialog.locator('[data-rcj="action"]')).to_have_text("Replace")
    expect(dialog.locator('[data-rcj="action"]')).to_have_class("btn btn-danger")
    dialog.locator('[data-rcj="action"]').click()
    expect(page.locator(".toast-stack")).to_be_visible()
    posts = page.evaluate("window.__formPosts")
    assert len(posts) == 2
    assert posts[1]["confirm"] == '{"replace":true}'
    assert {k: v for k, v in posts[1].items() if k != "confirm"} == posts[0]
