"""The wizard's Stages step in the browser: a new stage's name follows its type, "the top K of
each group" is offered only after a group phase, and the sidebar lists a stage that Save made."""

import re

import pytest
from playwright.sync_api import expect

from core.setup import wizard
from core.tests.factories import LeagueFactory
from soccer.stages import series
from tests.browser.picklist import pick


def _open(page, smoke):
    page.goto(f"/t/{smoke.tournament.slug}/stage-series/")
    return page.locator('form[data-stage-series]:has([data-league="SER"])')


def _save(page, block):
    with page.expect_response(
        lambda r: "/stage-series/" in r.url and r.request.method == "POST"
    ) as answer:
        block.get_by_role("button", name="Save", exact=True).filter(visible=True).click()
    assert answer.value.status < 400  # saved: a redirect back to the page


@pytest.mark.ledger("ST-11")
def test_top_k_of_each_group_is_offered_only_after_a_group_phase(host_page, smoke):
    league = LeagueFactory(tournament=smoke.tournament, abbrev="SER", name="Series")
    series.apply_series(
        league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=2),
            series.Row(name="Next", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
        ],
    )
    block = _open(host_page, smoke)
    top = block.locator('input[name="s.SER.1.intake"][value="group_top"]')
    best = block.locator('input[name="s.SER.1.intake"][value="best_n"]')
    expect(top).to_be_checked()
    expect(top).to_be_enabled()
    pick(block.locator('[id="s.SER.0.kind"]'), value="swiss")
    expect(top).to_be_disabled()
    expect(top.locator("xpath=ancestor::*[@data-pl-row][1]")).to_have_class(
        re.compile(r"\bd-none\b")
    )
    expect(best).to_be_checked()
    # Add stage, then Remove: the page is drawn again from the post, and the row still knows.
    host_page.locator("#add-stage-SER").click()
    remove = block.locator('button[name="remove_row"][value="SER.2"]')
    remove.click()
    expect(remove).to_have_count(0)
    expect(best).to_be_checked()
    pick(block.locator('[id="s.SER.0.kind"]'), value="group")
    expect(top).to_be_enabled()
    # Back after a group phase, the row takes the top 2 of each group again, also on Save.
    expect(top).to_be_checked()
    _save(host_page, block)
    league.tournament.refresh_from_db()
    meta = wizard.series_meta(league.tournament)[str(league.stages.get(name="Next").pk)]
    assert (meta["intake"], meta["k"]) == (series.GROUP_TOP, 2)


@pytest.mark.ledger("H-N63")
def test_a_new_stage_name_follows_its_type_and_the_last_round_box_keeps_its_choice(
    host_page, smoke
):
    LeagueFactory(tournament=smoke.tournament, abbrev="SER", name="Series")
    block = _open(host_page, smoke)
    name = block.locator('input[name="s.SER.0.name"]')
    kind = block.locator('[id="s.SER.0.kind"]')
    # Stage 1, a new stage's name follows its type until one is typed.
    expect(name).to_have_value("Swiss")
    expect(block.locator('input[name="s.SER.0.rounds"]')).to_have_attribute("placeholder", "5")
    pick(kind, value="group")
    expect(name).to_have_value("Group stage")
    name.fill("Opening")
    pick(kind, value="swiss")
    expect(name).to_have_value("Opening")

    # Stage 2, the last round starts ticked only for a knockout that plays the final.
    box = block.locator('input[type="checkbox"][name="s.SER.0.last"]')
    # A lone Swiss or round robin is ticked by hand (P05a).
    expect(box).not_to_be_checked()
    pick(kind, value="round_robin")
    expect(box).not_to_be_checked()
    pick(kind, value="knockout")
    pick(block.locator('[id="s.SER.0.size"]'), value="2")
    expect(box).to_be_checked()
    pick(block.locator('[id="s.SER.0.size"]'), value="round:4")
    expect(box).not_to_be_checked()
    # Once the host clicks it, the box keeps their choice.
    box.check()
    pick(kind, value="swiss")
    expect(box).to_be_checked()

    # Stage 3, removing a temporary stage keeps the previous last-round choice through two
    # server-rendered form replacements in Chromium.
    block.locator('[name="add_stage"]').click()
    block.locator('[name="remove_row"][value="SER.1"]').click()
    expect(box).to_be_checked()


def test_the_sidebar_lists_a_stage_made_by_save_with_its_fold_and_its_pin_star(host_page, smoke):
    """Save swaps the league's block only, so the sidebar's league is drawn from the answer."""
    league = LeagueFactory(tournament=smoke.tournament, abbrev="SER", name="Series")
    series.apply_series(league, [series.Row(name="Swiss", kind="swiss", rounds=3)])
    block = _open(host_page, smoke)
    node = host_page.locator(f'#app-sidebar [data-nav-node="league-{league.pk}"]')
    fold = node.locator(".side-toggle")
    stages = node.locator("a[data-pin-key]")
    fold.click()
    expect(stages).to_have_text(["Swiss"])
    host_page.locator("#add-stage-SER").click()
    block.locator('input[name="s.SER.1.name"]').fill("Finals")
    _save(host_page, block)
    # The league stays open as the host left it, and the new link is there without a reload.
    expect(stages).to_have_text(["Swiss", "Finals"])
    expect(stages.last).to_be_visible()
    # What the sidebar's scripts gave the old links, the new ones have too: a star and the fold.
    node.get_by_role("button", name="Pin SER · Finals").click()
    expect(host_page.locator("#nav-pinned a")).to_have_text(["SER · Finals"])
    fold.click()
    expect(stages.last).to_be_hidden()


def test_preview_does_not_save_an_empty_league_on_continue(host_page, smoke):
    """Exercise the wizard's background save after the preview replaces one form."""
    wizard.enable(smoke.tournament)
    wizard.go(smoke.tournament, wizard.Position("stages"))
    league = LeagueFactory(tournament=smoke.tournament, abbrev="SER", name="Series")
    block = _open(host_page, smoke)
    block.locator('[name="copy_preview"]').click()
    expect(block.locator("[data-copy-preview]")).to_be_visible()
    host_page.locator('input[name="s.SMK.0.name"]').fill("Updated")
    host_page.locator("form[data-wizard-continue] button").click()
    host_page.locator("[data-wizard-save]").click()
    expect(host_page.locator("form[data-stage-series]")).to_have_count(0)
    smoke.stage.refresh_from_db()
    assert smoke.stage.name == "Updated"
    assert not league.stages.exists()
