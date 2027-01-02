"""The judge screen designer's Flow tab (JavaScript): the Run flow and a group's flow drawn on the rule
graph editor, adding a node from its palette, changing a node in the editor's pop-up, wiring in the Connect
pop-up and by dragging a port, deleting a link with its cross, Save waiting for a Must fix, and "Select it" from
the Blocks tab. What the server checks, draws in a pop-up and compiles is tested beside the views
(rescue/tests/test_judge_flow*.py)."""

import re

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
    page.pending = set()
    page.on("request", lambda r: page.pending.add(r))
    page.on("requestfinished", lambda r: page.pending.discard(r))
    page.on("requestfailed", lambda r: page.pending.discard(r))
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-tab-flow")).to_be_visible()
    return page


def PREVIEW(response):
    """The designer's preview request (JSON): the page asks the server about the draft after each change.
    The graph editor's own checks go to the same URL as a form post and are not this."""
    request = response.request
    return (
        request.method == "POST"
        and response.url.rstrip("/").endswith("data")
        and "json" in request.headers.get("content-type", "")
    )


def settled(page):
    """Wait until no request has been open for 500 ms: a change is followed by the graph editor's
    check and, 200 ms later, the designer's preview, and each answer repaints the nodes."""
    quiet = 0
    while quiet < 5:
        page.wait_for_timeout(100)
        quiet = 0 if page.pending else quiet + 1


def api(page, expression):
    return page.evaluate(f"() => {{ const a = window.RCJDesigner.App.api; return {expression}; }}")


def flow_tab(page):
    page.locator("#jd-tab-flow").click()
    panel = page.locator("#jd-panel-flow")
    expect(panel.locator(".rg-node").first).to_be_visible()
    return panel


def pick_flow(panel, name):
    panel.get_by_role("button", name=re.compile(name)).click()


def add_node(panel, label):
    """Click one kind of node in the editor's palette."""
    panel.locator(".rg-palette .rg-chip").get_by_text(label, exact=True).click()


def node(panel, text):
    return panel.locator(".rg-node").filter(has_text=text)


def links(page, key="run"):
    return api(page, f"a.doc().flows['{key}'].links.length")


def undo_says(page, text):
    """The step Undo would take back is named in its title (the button is an icon)."""
    expect(page.locator("#jd-undo")).to_have_attribute("title", re.compile(f"Undo: {text}"))


def pop_up(page, panel, text, *, last=False):
    """Double-click the node whose text is ``text`` (the newest with ``last``): the editor's pop-up with the server's form for it."""
    found = node(panel, text)
    (found.last if last else found.first).locator(".rg-node-head").dblclick()
    dialog = page.locator("#rg-dialog")
    expect(dialog.locator("form[data-graph-form]")).to_be_visible()
    return dialog


def pick(dialog, field, value):
    """Tick ``value`` in the pick list of ``field`` of a pop-up."""
    wrap = dialog.locator(f'[data-field="{field}"]')
    wrap.locator("[data-pl-pop-btn]").click()
    wrap.locator(f'input[type=radio][value="{value}"]').check()


def apply(dialog):
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()


def _a_node_is_added_and_wired_in_the_connect_pop_up_and_each_step_is_named_in_undo(designer):
    page = designer
    panel = flow_tab(page)
    before = links(page)
    add_node(panel, "Clock running")
    undo_says(page, "Add node")
    add_node(panel, "is")
    expect(node(panel, "is Yes").last).to_be_visible()

    node(panel, "Clock is running").locator(".rg-node-head").click()
    new_cond = api(
        page, "a.doc().flows.run.nodes.at(-1).id"
    )  # the last made: not the zone's own "is Yes"
    panel.locator("[data-rg-connect-selected]").click()
    dialog = page.locator("#rg-dialog")
    block = dialog.locator("[data-connect-block][data-direction=to]")
    block.locator("[data-pl-pop-btn]").click()
    block.locator(f'input[type=radio][value="{new_cond}/in"]').check()
    block.get_by_role("button", name="Connect").click()
    undo_says(page, "Connect")
    assert links(page) == before + 1
    dialog.get_by_role("button", name="Done").click()
    page.locator("#jd-undo").click()
    assert links(page) == before


def _a_double_click_opens_the_pop_up_of_a_node_and_apply_changes_it_in_one_undo_step(designer):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    raise_id = api(page, "a.doc().flows.sc_stretch.nodes.find(n => n.do === 'raise').id")
    dialog = pop_up(page, panel, "Raise")
    expect(dialog.locator("#rg-popup-title")).to_have_text("Raise to at least N")
    expect(page.locator("#jd-panel-flow .fw-insp")).to_have_count(0)  # no inspector column
    dialog.locator('[data-field="n"] input').fill("2")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert api(page, f"a.doc().flows.sc_stretch.nodes.find(n => n.id === '{raise_id}').n") == 2
    expect(node(panel, "at least 2")).to_have_count(1)  # the node's title follows
    expect(page.locator("#jd-save")).to_be_enabled()
    undo_says(page, "Change")

    page.locator("#jd-undo").click()
    assert api(page, f"a.doc().flows.sc_stretch.nodes.find(n => n.id === '{raise_id}').n") == 3
    expect(node(panel, "at least 3")).to_have_count(1)


def _enter_on_a_selected_node_opens_its_pop_up_and_a_changed_action_redraws_the_form(designer):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    advance = node(panel, "Advance to next stretch").first
    advance.focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog.locator('[data-field="do"]')).to_be_visible()
    expect(dialog.locator('[data-field="tgt"]')).to_have_count(0)  # advancing has no target
    pick(dialog, "do", "add")
    expect(dialog.locator('[data-field="tgt"]')).to_be_visible()  # the server drew the form again
    expect(dialog.locator('[data-field="n"]')).to_be_visible()
    apply(dialog)
    assert api(page, "a.doc().flows.sc_stretch.nodes.some(n => n.do === 'add' && n.scope)")


def _a_port_dragged_onto_a_port_makes_a_link_and_its_x_deletes_it(designer):
    page = designer
    panel = flow_tab(page)
    add_node(panel, "Clock running")
    add_node(panel, "is")
    settled(page)  # the answers redraw the tab: measure after them
    before = links(page)

    panel.locator(".fw-canvas").evaluate(
        "e => { e.style.height = '900px'; }"
    )  # room for every node: no panning here
    source = node(panel, "Clock is running").locator(".rg-port-out .rg-dot")
    target = node(panel, "is Yes").last.locator(".rg-port-in .rg-dot")
    source.evaluate(
        "e => e.scrollIntoView({block: 'center', behavior: 'instant'})"
    )  # clear of the sticky bars
    a, b = source.bounding_box(), target.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=8)
    page.mouse.up()
    undo_says(page, "Connect")
    assert links(page) == before + 1

    wire = panel.get_by_role("button", name=re.compile("Link from Clock is running"))
    wire.click(force=True)  # the wire's own hit area; it is thin
    panel.get_by_role("button", name="Remove this link").click()
    assert links(page) == before
    undo_says(page, "Delete link")


def _undoing_a_move_puts_the_node_back_on_the_canvas(designer):
    page = designer
    # the editor checks a flow it has just loaded and repaints its nodes: measure after that
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.rstrip("/").endswith("data")
    ) as checked:
        panel = flow_tab(page)
    checked.value.finished()
    loop = api(page, "a.doc().flows.run.nodes.find(n => n.type === 'loop').id")
    el = panel.locator(f"#rg-node-{loop}")
    start = api(page, f"a.doc().flows.run.nodes.find(n => n.id === '{loop}').x")
    left = el.evaluate("e => e.style.left")
    el.evaluate(
        "e => e.scrollIntoView({block: 'center', behavior: 'instant'})"
    )  # clear of the sticky bars
    head = el.locator(".rg-node-head").bounding_box()
    page.mouse.move(head["x"] + 20, head["y"] + 10)
    page.mouse.down()
    page.mouse.move(head["x"] + 90, head["y"] + 40, steps=6)
    page.mouse.up()
    undo_says(page, "Move node")
    assert api(page, f"a.doc().flows.run.nodes.find(n => n.id === '{loop}').x") != start
    assert el.evaluate("e => e.style.left") != left

    page.locator("#jd-undo").click()
    assert api(page, f"a.doc().flows.run.nodes.find(n => n.id === '{loop}').x") == start
    assert el.evaluate("e => e.style.left") == left  # the canvas follows the flow


def _a_wire_the_rules_refuse_is_not_made_and_says_why(designer):
    """The editor asks the server: a source of a number cannot feed an is."""
    page = designer
    panel = flow_tab(page)
    add_node(panel, "Time left")
    add_node(panel, "is")
    # the editor's check and the designer's preview each redraw: measure once the page shows both
    expect(node(panel, "is Yes").last).to_contain_text("1 note")
    expect(panel.locator(".fw-checks")).to_contain_text("has no input")
    before = links(page)
    panel.locator(".fw-canvas").evaluate("e => { e.style.height = '900px'; }")
    source = node(panel, "Time left").locator(".rg-port-out .rg-dot")
    target = node(panel, "is Yes").last.locator(".rg-port-in .rg-dot")
    source.evaluate("e => e.scrollIntoView({block: 'center', behavior: 'instant'})")
    a, b = source.bounding_box(), target.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=8)
    page.mouse.up()
    expect(panel.locator("#rg-hint")).to_contain_text("compare for a number")
    assert links(page) == before


def _save_waits_for_a_must_fix_and_the_checks_list_it(designer):
    page = designer
    panel = flow_tab(page)
    add_node(panel, "Loop over the map")
    dialog = pop_up(page, panel, "For each stretch of the route", last=True)
    pick(dialog, "until", "never")  # a loop with no exit
    apply(dialog)
    save = page.locator("#jd-save")
    expect(save).to_have_text(re.compile(r"Fix \d+ problems? to save"))
    expect(save).to_be_disabled()
    save.click(force=True)  # the button says why it waits: the click lists the problems
    expect(page.locator("details[data-card=checks]")).to_have_attribute("open", "")
    expect(page.locator("#jd-cards").get_by_text("no exit", exact=False)).to_be_visible()
    problem = panel.locator(
        ".rg-node.rg-invalid"
    )  # the server's check is drawn on the node and in its pop-up
    expect(problem).to_have_count(1)
    expect(problem).to_contain_text("1 problem")
    expect(panel.locator(".fw-checks")).to_contain_text("no exit")
    dialog = pop_up(page, panel, "For each stretch of the route", last=True)
    expect(dialog.locator(".alert-danger")).to_contain_text("no exit")

    pick(dialog, "until", "end")
    apply(dialog)
    expect(save).to_have_text("Save judge screen")
    expect(save).to_be_enabled()


def _a_groups_repeat_is_read_from_the_run_flow_and_select_it_opens_the_node(designer):
    page = designer
    page.locator("#jd-tab-blocks").click()
    row = page.locator('#jd-panel-blocks [data-row^="grp:"]', has_text="Stretch").filter(
        has_text="Once per stretch"
    )
    expect(row).to_have_count(1)
    row.locator(".bk-head").click()
    expect(row.get_by_text("from the Run flow")).to_be_visible()
    expect(page.locator("#jd-panel-blocks select[data-f=g-repeat]")).to_have_count(0)
    row.get_by_role("button", name="Select it").click()
    expect(page.locator("#jd-tab-flow")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#jd-panel-flow .rg-node.is-selected")).to_contain_text(
        "Show group Stretch"
    )
    assert page.url.endswith("#flow")


def _a_screen_button_can_be_hidden_until_a_flow_shows_it(designer):
    page = designer
    page.locator("#jd-tab-blocks").click()
    panel = page.locator("#jd-panel-blocks")
    panel.get_by_role("button", name="+ New block").click()
    inspector = panel.locator('[data-row="new-block"]')
    inspector.get_by_label("Kind").select_option("button")
    inspector.get_by_label("Label", exact=True).fill("Danger zone")
    inspector.get_by_label("Hidden until a flow shows it").check()
    inspector.get_by_role("button", name="Add block").click()
    assert api(page, "a.doc().blocks.at(-1).kind") == "button"
    assert api(page, "a.doc().blocks.at(-1).start_hidden") is True
    assert api(page, "a.doc().blocks.at(-1).link") is None


def _wiring_a_loop_to_a_new_group_grows_its_tile_so_the_preview_is_accepted(designer):
    """A group drawn per stretch needs a heading's height more: the Flow tab grows the tile in the same step."""
    page = designer
    page.locator("#jd-tab-blocks").click()
    blocks = page.locator("#jd-panel-blocks")
    blocks.get_by_role("button", name="+ New block").click()
    inspector = blocks.locator('[data-row="new-block"]')
    inspector.get_by_label("Kind").select_option("counter")
    inspector.get_by_label("Label", exact=True).fill("Gate count")
    inspector.get_by_label("Linked to").select_option(label="Not linked")
    inspector.get_by_role("button", name="Add block").click()
    blocks.get_by_role("button", name="+ New group").click()
    inspector = blocks.locator('[data-row="new-group"]')
    inspector.get_by_label("Label", exact=True).fill("Gate")
    inspector.get_by_label("Gate count").check()
    inspector.get_by_role("button", name="Add group").click()

    page.locator("#jd-tab-screen").click()
    page.get_by_role(
        "button", name="Start", exact=True
    ).click()  # the Scoring page of a Line screen has no room left
    chip = page.locator("#jd-pal [data-pal^='g:']", has_text="Gate")
    chip.focus()
    page.keyboard.press("Enter")
    gate = api(page, "a.doc().groups.at(-1).id")
    tile_h = f"a.doc().layouts.start.land.find(t => t.ref === 'g:{gate}').h"
    for _ in range(20):  # down to the least height its blocks need at this width
        page.keyboard.press("Shift+ArrowUp")
    once = api(page, tile_h)

    panel = flow_tab(page)
    add_node(panel, "Show")
    dialog = pop_up(page, panel, "Show", last=True)
    pick(dialog, "tgt", f"g:{gate}")
    apply(dialog)
    show = api(page, "a.doc().flows.run.nodes.at(-1).id")
    add_node(panel, "Loop over the map")
    node(panel, "For each stretch of the route").last.locator(".rg-node-head").click()
    panel.locator("[data-rg-connect-selected]").click()
    dialog = page.locator("#rg-dialog")
    block = dialog.locator("[data-connect-block][data-direction=to]")
    block.locator("[data-pl-pop-btn]").click()
    block.locator(f'input[type=radio][value="{show}/in"]').check()
    with page.expect_response(PREVIEW) as preview:
        block.get_by_role("button", name="Connect").click()
    dialog.get_by_role("button", name="Done").click()
    page.wait_for_function(  # the heading of a group drawn per stretch
        f"() => {{ const a = window.RCJDesigner.App.api; return {tile_h} > {once}; }}"
    )
    assert preview.value.status == 200, preview.value.text()  # the server accepts the arrangement
    preview.value.finished()
    expect(page.locator("#jd-save")).to_have_text(
        "Save judge screen"
    )  # a new group is put where the tablet still shows it big enough


def _a_score_actions_pop_up_offers_only_its_scopes_and_refuses_a_decimal_number(designer):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    add_node(panel, "Add N")
    assert api(page, "a.doc().flows.sc_stretch.nodes.at(-1).scope") == "stretch"
    dialog = pop_up(page, panel, "Add 1")
    scopes = dialog.locator('[data-field="scope"] input[type=radio]')
    assert [s.get_attribute("value") for s in scopes.all()] == [
        "stretch"
    ]  # Lack of progress is a field of the stretch list

    number = dialog.locator('[data-field="n"] input')
    number.fill("2.5")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator('[data-field="n"] [data-field-error]')).to_have_text(
        "Enter a whole number."
    )
    number.fill("2")
    with page.expect_response(PREVIEW) as preview:
        dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert api(page, "a.doc().flows.sc_stretch.nodes.at(-1).n") == 2
    assert preview.value.status == 200, preview.value.text()


def _a_new_score_action_gets_a_random_id_and_deleting_asks_only_when_other_stages_share_it(
    designer,
):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    with page.expect_response(PREVIEW) as preview:
        add_node(panel, "Add N")
    preview.value.finished()  # the answer replaces the page's data: set the other stages after it
    node_id = api(page, "a.doc().flows.sc_stretch.nodes.at(-1).id")
    api(page, "(a.data().shared_with = ['Line Entry', 'Line Final'], 0)")
    assert re.fullmatch(r"s[0-9a-z]{6}", node_id)
    count = api(page, "a.doc().flows.sc_stretch.nodes.length")
    pop = pop_up(page, panel, "Add 1")
    pop.get_by_role("button", name="Remove node").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Removes this score action from Line Entry, Line Final too.")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    assert api(page, "a.doc().flows.sc_stretch.nodes.length") == count  # cancelling keeps the node
    pop.get_by_role("button", name="Remove node").click()
    dialog.get_by_role("button", name="Delete the score action").click()
    assert api(page, "a.doc().flows.sc_stretch.nodes.length") == count - 1

    add_node(panel, "Add N")
    settled(page)  # the answer brings the server's data back: no stage shares this node
    node(panel, "Add 1").first.press("Delete")  # nobody shares it: nothing is asked
    assert api(page, "a.doc().flows.sc_stretch.nodes.length") == count - 1


def _the_canvas_sits_in_its_card_fits_every_node_and_clips_what_is_panned_out(designer):
    page = designer
    panel = flow_tab(page)
    inside = """() => {
      const card = document.querySelector('#jd-panel-flow .fw-card').getBoundingClientRect();
      const canvas = document.querySelector('#jd-panel-flow .rg-canvas').getBoundingClientRect();
      const nodes = [...document.querySelectorAll('#jd-panel-flow .rg-node')].map(n => n.getBoundingClientRect());
      const within = (r, f) => r.left >= f.left - 1 && r.right <= f.right + 1 && r.top >= f.top - 1 && r.bottom <= f.bottom + 1;
      return {canvasInCard: within(canvas, card), nodesInCanvas: nodes.every(r => within(r, canvas)), count: nodes.length};
    }"""
    seen = page.evaluate(inside)
    assert (
        seen["count"] > 2 and seen["canvasInCard"] and seen["nodesInCanvas"]
    )  # the first view fits all

    page.evaluate("() => RuleGraph.view.set(900, 600, 1)")  # panned far away
    clip = page.evaluate(
        """() => {
      const canvas = document.querySelector('#jd-panel-flow .rg-canvas');
      const r = canvas.getBoundingClientRect();
      const node = document.querySelector('#jd-panel-flow .rg-node').getBoundingClientRect();
      const hit = document.elementFromPoint(node.left + 5, node.top + 5);
      return {hidden: getComputedStyle(canvas).overflow, view: getComputedStyle(canvas.querySelector('.rg-view')).overflow,
              outside: node.left > r.right || node.top > r.bottom, hit: !!(hit && hit.closest('.rg-node'))};
    }"""
    )
    assert clip["hidden"] == "hidden" and clip["view"] in ("hidden", "clip")
    assert (
        clip["outside"] and not clip["hit"]
    )  # a node out of the card is not drawn or reachable there
    panel.get_by_role("button", name="Fit").click()
    assert page.evaluate(inside)["nodesInCanvas"]


EVIL = 'x"><img src=x onerror="window.__xss = 1">'


def _an_id_with_markup_is_escaped_in_the_flow_and_blocks_tabs(designer):
    """The server refuses such ids on save; the page still must not run them (the draft is built in memory)."""
    page = designer
    page.evaluate(
        """(evil) => {
        const a = window.RCJDesigner.App.api;
        a.commit('Evil', () => {
          const d = a.doc();
          d.flows.run.nodes.push({id: evil, type: 'loop', over: 'once', until: 'end', x: 5, y: 5});
          d.blocks.push({id: evil, kind: 'yesno', label: 'Evil block', enter: 'buttons', link: null});
        });
      }""",
        EVIL,
    )
    panel = flow_tab(page)
    page.evaluate(
        "(evil) => window.RCJDesigner.App.api.select({t: 'node', id: 'run:' + evil})", EVIL
    )
    expect(panel.locator(".rg-node.is-selected")).to_have_count(1)
    expect(panel.locator(".rg-node.is-selected")).to_contain_text("Once for the whole run")
    page.evaluate("(evil) => window.RCJDesigner.App.api.select({t: 'blk', id: evil})", EVIL)
    expect(
        page.locator("#jd-panel-blocks .bk-row.is-open").get_by_label("Label", exact=True)
    ).to_have_value("Evil block")
    assert page.evaluate("() => window.__xss === undefined")
    assert page.locator("#jd-panel-flow img[src=x], #jd-panel-blocks img[src=x]").count() == 0
    page.console_errors.clear()  # the server refuses an id with markup: the preview is a 400


def _a_node_put_back_keeps_the_block_it_read(designer):
    # what Undo after a delete does: the node is added again with its settings
    block = designer.evaluate(
        """() => {
          const doc = { blocks: [{ id: 'a', kind: 'yesno' }, { id: 'b', kind: 'yesno' }], groups: [], flows: {} };
          const spec = { type: 'src', key: 'answer', block: 'b' };
          return RCJDesigner.Flow.addNode({ doc, data: {} }, 'run', spec, { id: 'n1', x: 0, y: 0 }).block;
        }"""
    )
    assert block == "b"


def test_the_flow_tab_adds_opens_changes_and_deletes_nodes(designer):
    """One designer world for the node pop-up and the palette; ends with markup in an id."""
    stages(
        designer,
        _a_node_put_back_keeps_the_block_it_read,
        _a_node_is_added_and_wired_in_the_connect_pop_up_and_each_step_is_named_in_undo,
        _a_double_click_opens_the_pop_up_of_a_node_and_apply_changes_it_in_one_undo_step,
        _enter_on_a_selected_node_opens_its_pop_up_and_a_changed_action_redraws_the_form,
        _a_score_actions_pop_up_offers_only_its_scopes_and_refuses_a_decimal_number,
        _a_new_score_action_gets_a_random_id_and_deleting_asks_only_when_other_stages_share_it,
        _an_id_with_markup_is_escaped_in_the_flow_and_blocks_tabs,
    )


def test_the_flow_tab_wires_moves_and_holds_save_for_a_must_fix(designer):
    """One designer world for the canvas, the wires and what they change on the other tabs."""
    stages(
        designer,
        _the_canvas_sits_in_its_card_fits_every_node_and_clips_what_is_panned_out,
        _a_port_dragged_onto_a_port_makes_a_link_and_its_x_deletes_it,
        _a_wire_the_rules_refuse_is_not_made_and_says_why,
        _undoing_a_move_puts_the_node_back_on_the_canvas,
        _save_waits_for_a_must_fix_and_the_checks_list_it,
        _a_groups_repeat_is_read_from_the_run_flow_and_select_it_opens_the_node,
        _a_screen_button_can_be_hidden_until_a_flow_shows_it,
        _wiring_a_loop_to_a_new_group_grows_its_tile_so_the_preview_is_accepted,
    )
