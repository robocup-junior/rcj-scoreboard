"""The judge screen designer's Blocks tab (JavaScript): making, renaming and grouping blocks, and
what a group shows read-only from the Run flow. The Flow tab is tested in test_rescue_judge_flow.py;
what Save writes and refuses beside the views (rescue/tests/test_judge_designer.py)."""

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.tests.factories import RescueMapFactory
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage
from tests.browser.designer_pages import stages

pytestmark = pytest.mark.usefixtures("loop_screens")

LOP = "Lack of progress · Stretches between checkpoints"


@pytest.fixture
def designer(db, context, live_server, page):
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    client = Client()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.HOST))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-tab-blocks")).to_be_visible()
    return page


def api(page, expression):
    return page.evaluate(f"() => {{ const a = window.RCJDesigner.App.api; return {expression}; }}")


def blocks_tab(page):
    page.locator("#jd-tab-blocks").click()
    return page.locator("#jd-panel-blocks")


def add_block(panel, label, kind, link):
    """Fills the New block row and adds it; the new block's row stays open. Returns that row."""
    panel.get_by_role("button", name="+ New block").click()
    form = panel.locator('[data-row="new-block"]')
    form.get_by_label("Kind").select_option(kind)
    form.get_by_label("Label", exact=True).fill(label)
    form.get_by_label("Linked to").select_option(label=link)
    form.get_by_role("button", name="Add block").click()
    return panel.locator(".bk-row.is-open")


def _a_new_block_is_linked_marked_as_added_here_and_renamed(designer):
    page = designer
    panel = blocks_tab(page)
    row = add_block(panel, "Robot touched the wall", "counter", LOP)

    expect(row).to_contain_text("Added in this stage")
    expect(row).to_contain_text(LOP)
    assert api(page, "a.doc().blocks.at(-1).link") == {"input": "in_stretches", "field": "lop"}
    assert api(page, "a.doc().blocks.at(-1).origin") == "stage"

    row.get_by_label("Label", exact=True).fill("Robot touched a wall")
    expect(panel.locator(".bk-row", has_text="Robot touched a wall")).to_have_count(1)
    expect(page.locator("#jd-save")).to_be_enabled()
    page.locator("#jd-undo").click()
    page.locator("#jd-undo").click()  # the rename, then the new block
    expect(panel.locator(".bk-row", has_text="Robot touched")).to_have_count(0)


def _moving_a_block_in_a_group_keeps_the_focus_and_says_where_it_went(designer):
    page = designer
    panel = blocks_tab(page)
    group = api(page, "a.doc().groups.find((g) => g.members.length > 1)")
    panel.locator(f'[data-toggle="grp:{group["id"]}"]').click()
    first = group["members"][0]
    down = panel.locator(f'[data-act="gm-down"][data-m="{first}"]')
    for position in range(2, len(group["members"]) + 1):
        down.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#jd-say")).to_contain_text(f"is now {position} of")
    expect(panel.locator(f'[data-act="gm-up"][data-m="{first}"]')).to_be_focused()


def _a_composed_label_taken_under_a_press_does_not_eat_the_click(designer):
    page = designer
    panel = blocks_tab(page)
    add_block(panel, "Gate open", "checkbox", "Not linked")
    field = panel.locator(".bk-row.is-open").get_by_label("Label", exact=True)
    other = panel.locator(".bk-head", has_text="Exit bonus reached")
    other.hover()
    page.mouse.down()
    field.evaluate(
        "(e) => { e.value = 'Gate shut'; e.dispatchEvent(new CompositionEvent('compositionend', {bubbles: true})); }"
    )
    page.mouse.up()
    expect(other).to_have_attribute("aria-expanded", "true")
    expect(panel.locator(".bk-head", has_text="Gate shut")).to_have_count(1)


def _a_row_is_a_button_that_opens_in_place_one_at_a_time_and_a_check_opens_its_row(designer):
    page = designer
    panel = blocks_tab(page)
    add_block(panel, "Gate open", "checkbox", "Not linked")
    heads = panel.locator(".bk-head")
    gate = panel.locator(".bk-head", has_text="Gate open")
    expect(gate).to_have_attribute("aria-expanded", "true")  # a new block opens expanded

    other = panel.locator(".bk-head", has_text="Exit bonus reached")
    other.click()
    expect(other).to_have_attribute("aria-expanded", "true")
    expect(gate).to_have_attribute("aria-expanded", "false")
    expect(heads.and_(page.locator('[aria-expanded="true"]'))).to_have_count(1)
    other.click()
    expect(other).to_have_attribute("aria-expanded", "false")
    other.focus()
    page.keyboard.press(
        "Enter"
    )  # by keyboard, and the focus stays on the head the repaint replaced
    expect(other).to_have_attribute("aria-expanded", "true")
    expect(other).to_be_focused()

    # a Check about the unlinked block opens the block's row
    page.locator("#jd-cards .jd-check", has_text="Gate open").first.click()
    expect(gate).to_have_attribute("aria-expanded", "true")
    expect(panel.locator(".bk-row.is-open").get_by_label("Label", exact=True)).to_have_value(
        "Gate open"
    )


def _a_group_takes_blocks_and_deleting_it_leaves_them_unplaced_in_a_valid_arrangement(designer):
    page = designer
    panel = blocks_tab(page)
    add_block(panel, "Gate open", "checkbox", "Not linked")
    panel.get_by_role("button", name="+ New group").click()
    form = panel.locator('[data-row="new-group"]')
    form.get_by_label("Label", exact=True).fill("Gate")
    form.get_by_label("Gate open").check()
    form.get_by_role("button", name="Add group").click()
    expect(panel.locator('[data-row^="grp:"]', has_text="Gate")).to_have_count(1)
    assert api(page, "a.doc().groups.at(-1).members.length") == 1

    # a placed group goes with its tile; its members stay as blocks, placed nowhere
    evacuation = api(page, "a.doc().groups.find(g => g.label === 'Evacuation zone').id")
    row = panel.locator('[data-row^="grp:"]', has_text="Evacuation zone")
    row.locator(".bk-head").click()
    row.get_by_role("button", name="Delete group").click()
    assert api(page, "a.doc().groups.map(g => g.label)") == ["Stretch", "Gate"]
    assert api(page, "a.doc().blocks.some(b => b.label === 'Exit bonus reached')")
    assert not api(
        page,
        f"Object.values(a.doc().layouts).some(p => Object.values(p).some(arr => arr.some(t => t.ref === 'g:{evacuation}')))",
    )


def _a_block_joining_a_placed_group_leaves_its_own_tile_and_the_group_tile_stays_valid(
    designer,
):
    """Runs the operation on a copy of the draft: placing a block by hand takes a long drag."""
    result = designer.evaluate(
        """() => {
        const D = window.RCJDesigner, S = D.App.state(), info = S.data.bundle.tiles;
        const doc = JSON.parse(JSON.stringify(S.doc)), g = doc.groups.find(x => x.label === 'Stretch');
        doc.blocks.push({id: 'extra', kind: 'counter', label: 'Extra', enter: 'stepper', link: null, origin: 'stage'});
        const arr = doc.layouts.scoring.land, lim = D.Layouts.limits(doc, info, 'b:extra');
        arr.push(Object.assign({ref: 'b:extra'}, D.Layouts.spot(arr, lim, D.Layouts.area(info.grid, 'scoring', 'land'))));
        const ctx = {api: {newId: p => p + '1'}, doc, controls: {}, data: S.data};
        D.BlockOps.addMember(ctx, g, 'extra');
        const tile = arr.find(t => t.ref === 'g:' + g.id), want = D.Layouts.limits(doc, info, 'g:' + g.id);
        return {own: arr.some(t => t.ref === 'b:extra'), h: tile && tile.h, min: want.min[1],
                overlaps: arr.some((t, i) => arr.slice(i + 1).some(o => D.Layouts.overlap(t, o)))};
      }"""
    )
    assert result["own"] is False
    assert result["h"] is None or result["h"] >= result["min"]
    assert result["overlaps"] is False


def _the_checks_card_sits_below_the_lists_and_an_input_no_block_reaches_opens_a_linked_new_block(
    designer,
):
    page = designer
    panel = blocks_tab(page)
    row = panel.locator('[data-row="blk:in_exit"]')
    row.locator(".bk-head").click()
    row.get_by_role("button", name="Delete block").click()

    checks = page.locator("#jd-cards .jd-card[data-card=checks]")
    lists = panel.locator(".bk-main .panel")
    expect(lists).to_have_count(2)  # Blocks, Groups
    assert box(checks)["y"] >= box(lists.last)["y"] + box(lists.last)["height"]
    assert box(checks)["width"] == box(lists.last)["width"]  # not a side column

    todo = checks.locator(".jd-check", has_text="in_exit")
    expect(todo).to_have_text(
        "To doExit bonus reached (in_exit) is not on the judge screen → add a block linked to it."
    )
    todo.click()
    form = panel.locator('[data-row="new-block"]')
    expect(form.get_by_label("Linked to")).to_have_value("in_exit|||")
    expect(form.get_by_label("Label", exact=True)).to_have_value("Exit bonus reached")


def box(locator):
    """The box of a card the page may be drawing again (the server's check answer redraws it)."""
    for _ in range(20):
        found = locator.bounding_box()
        if found:
            return found
        locator.page.evaluate("() => new Promise(requestAnimationFrame)")
    raise AssertionError(f"{locator} is not on screen")


def test_the_blocks_tab_makes_links_groups_and_opens_blocks(designer):
    """One designer world for every Blocks tab operation."""
    stages(
        designer,
        _a_new_block_is_linked_marked_as_added_here_and_renamed,
        _moving_a_block_in_a_group_keeps_the_focus_and_says_where_it_went,
        _a_composed_label_taken_under_a_press_does_not_eat_the_click,
        _a_row_is_a_button_that_opens_in_place_one_at_a_time_and_a_check_opens_its_row,
        _a_group_takes_blocks_and_deleting_it_leaves_them_unplaced_in_a_valid_arrangement,
        _a_block_joining_a_placed_group_leaves_its_own_tile_and_the_group_tile_stays_valid,
        _the_checks_card_sits_below_the_lists_and_an_input_no_block_reaches_opens_a_linked_new_block,
    )
