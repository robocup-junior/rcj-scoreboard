"""The judge screen designer's Flow tab (JavaScript): the Run flow and a group's flow drawn on the rule
graph editor, adding a node from its palette, wiring by "Connect to" and by dragging a port, deleting a
link with its cross, Save waiting for a Must fix, and "Select it" from the Blocks tab. What the server checks and compiles is tested beside the views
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


def test_the_run_flow_shows_the_groups_and_a_group_flow_its_rules_as_nodes(designer):
    page = designer
    panel = flow_tab(page)
    expect(node(panel, "For each stretch of the route")).to_have_count(1)
    expect(node(panel, "Show group Stretch")).to_have_count(1)
    expect(node(panel, "Show group Evacuation zone")).to_have_count(1)

    pick_flow(panel, "Group · Stretch")
    expect(node(panel, "Checkpoint reached")).not_to_have_count(0)
    expect(node(panel, "Raise")).to_have_count(1)
    expect(node(panel, "Raise").get_by_text("changes scores")).to_be_visible()
    expect(
        node(panel, "Advance to next stretch").first.get_by_text("no score effect", exact=False)
    ).to_be_visible()


def test_a_node_is_added_and_wired_with_connect_to_and_each_step_is_named_in_undo(designer):
    page = designer
    panel = flow_tab(page)
    before = links(page)
    add_node(panel, "Clock running")
    expect(page.locator("#jd-undo")).to_contain_text("Add node")
    add_node(panel, "is / is not")
    expect(node(panel, "is Yes").last).to_be_visible()

    node(panel, "Clock is running").locator(".rg-node-head").click()
    new_cond = api(
        page, "a.doc().flows.run.nodes.at(-1).id"
    )  # the last made: not the zone's own "is Yes"
    panel.locator("#fw-connect").select_option(value=new_cond)
    expect(page.locator("#jd-undo")).to_contain_text("Connect")
    assert links(page) == before + 1
    page.locator("#jd-undo").click()
    assert links(page) == before


def test_a_port_dragged_onto_a_port_makes_a_link_and_its_x_deletes_it(designer):
    page = designer
    panel = flow_tab(page)
    add_node(panel, "Clock running")
    with page.expect_response(PREVIEW) as preview:
        add_node(panel, "is / is not")
    preview.value.finished()  # the answer redraws the tab: measure after it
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
    expect(page.locator("#jd-undo")).to_contain_text("Connect")
    assert links(page) == before + 1

    wire = panel.get_by_role("button", name=re.compile("Link from Clock is running"))
    wire.click(force=True)  # the wire's own hit area; it is thin
    panel.get_by_role("button", name="Remove this link").click()
    assert links(page) == before
    expect(page.locator("#jd-undo")).to_contain_text("Delete link")


def test_undoing_a_move_puts_the_node_back_on_the_canvas(designer):
    page = designer
    panel = flow_tab(page)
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
    expect(page.locator("#jd-undo")).to_contain_text("Move node")
    assert api(page, f"a.doc().flows.run.nodes.find(n => n.id === '{loop}').x") != start
    assert el.evaluate("e => e.style.left") != left

    page.locator("#jd-undo").click()
    assert api(page, f"a.doc().flows.run.nodes.find(n => n.id === '{loop}').x") == start
    assert el.evaluate("e => e.style.left") == left  # the canvas follows the flow


def test_a_wire_the_rules_refuse_is_not_made_and_says_why(designer):
    """The editor asks the server: a source of a number cannot feed an is / is not."""
    page = designer
    panel = flow_tab(page)
    add_node(panel, "Time left")
    add_node(panel, "is / is not")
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


def test_save_waits_for_a_must_fix_and_the_checks_list_it(designer):
    page = designer
    panel = flow_tab(page)
    add_node(panel, "Loop over the map")
    panel.get_by_label("Until").select_option("never")  # a loop with no exit
    save = page.locator("#jd-save")
    expect(save).to_have_text(re.compile(r"Fix \d+ problems? to save"))
    expect(save).to_be_disabled()
    save.click(force=True)  # the button says why it waits: the click lists the problems
    expect(page.locator("details[data-card=checks]")).to_have_attribute("open", "")
    expect(page.locator("#jd-cards").get_by_text("no exit", exact=False)).to_be_visible()
    problem = panel.locator(
        ".rg-node.rg-invalid"
    )  # the server's check is drawn on the node and in the inspector
    expect(problem).to_have_count(1)
    expect(problem).to_contain_text("1 problem")
    expect(panel.locator(".fw-insp .jd-err")).to_contain_text("no exit")

    panel.get_by_label("Until").select_option("end")
    expect(save).to_have_text("Save judge screen")
    expect(save).to_be_enabled()


def test_a_groups_repeat_is_read_from_the_run_flow_and_select_it_opens_the_node(designer):
    page = designer
    page.locator("#jd-tab-blocks").click()
    row = page.locator("#jd-panel-blocks tr", has_text="Stretch").filter(
        has_text="Once per stretch"
    )
    expect(row).to_have_count(1)
    expect(row.get_by_text("from the Run flow")).to_be_visible()
    expect(page.locator("#jd-panel-blocks select[data-f=g-repeat]")).to_have_count(0)
    row.get_by_role("button", name="Select it").click()
    expect(page.locator("#jd-tab-flow")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#jd-panel-flow .rg-node.is-selected")).to_contain_text(
        "Show group Stretch"
    )
    assert page.url.endswith("#flow")


def test_a_screen_button_can_be_hidden_until_a_flow_shows_it(designer):
    page = designer
    page.locator("#jd-tab-blocks").click()
    panel = page.locator("#jd-panel-blocks")
    panel.locator(".bk-main").get_by_role("button", name="+ New block").click()
    inspector = panel.locator(".bk-insp")
    inspector.get_by_label("Kind").select_option("button")
    inspector.get_by_label("Label", exact=True).fill("Danger zone")
    inspector.get_by_label("Hidden until a flow shows it").check()
    inspector.get_by_role("button", name="Add block").click()
    assert api(page, "a.doc().blocks.at(-1).kind") == "button"
    assert api(page, "a.doc().blocks.at(-1).start_hidden") is True
    assert api(page, "a.doc().blocks.at(-1).link") is None


def test_wiring_a_loop_to_a_new_group_grows_its_tile_so_the_preview_is_accepted(designer):
    """A group drawn per stretch is one row taller at least: the Flow tab grows the tile in the same step."""
    page = designer
    page.locator("#jd-tab-blocks").click()
    blocks = page.locator("#jd-panel-blocks")
    blocks.locator(".bk-main").get_by_role("button", name="+ New block").click()
    inspector = blocks.locator(".bk-insp")
    inspector.get_by_label("Kind").select_option("counter")
    inspector.get_by_label("Label", exact=True).fill("Gate count")
    inspector.get_by_label("Linked to").select_option(label="Not linked")
    inspector.get_by_role("button", name="Add block").click()
    blocks.locator(".bk-main").get_by_role("button", name="+ New group").click()
    inspector.get_by_label("Label", exact=True).fill("Gate")
    inspector.get_by_label("Gate count").check()
    inspector.get_by_role("button", name="Add group").click()

    page.locator("#jd-tab-screen").click()
    chip = page.locator("#jd-pal [data-pal^='g:']", has_text="Gate")
    chip.focus()
    page.keyboard.press("Enter")
    gate = api(page, "a.doc().groups.at(-1).id")
    tile_h = f"a.doc().layouts.scoring.land.find(t => t.ref === 'g:{gate}').h"
    once = api(page, tile_h)

    panel = flow_tab(page)
    add_node(panel, "Show")
    panel.get_by_label("Target").select_option(label="Group Gate")
    show = api(page, "a.doc().flows.run.nodes.at(-1).id")
    add_node(panel, "Loop over the map")
    with page.expect_response(PREVIEW) as preview:
        panel.locator("#fw-connect").select_option(value=show)
    assert api(page, tile_h) == once + 1  # the heading row of a group drawn per stretch
    assert preview.value.status == 200, preview.value.text()  # the server accepts the arrangement
    preview.value.finished()
    expect(page.locator("#jd-save")).to_have_text("Save judge screen")


def test_a_score_action_offers_only_the_scopes_its_target_can_have(designer):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    add_node(panel, "Add N")
    scopes = panel.locator(".fw-insp select[data-f=nf-scope] option")
    expect(scopes).to_have_text(["this stretch"])  # Lack of progress is a field of the stretch list
    assert api(page, "a.doc().flows.sc_stretch.nodes.at(-1).scope") == "stretch"


def test_a_decimal_in_a_score_actions_number_is_cut_to_a_whole_number_and_the_preview_is_accepted(
    designer,
):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    add_node(panel, "Add N")
    number = panel.locator(".fw-insp input[data-f=nf-n]")
    with page.expect_response(PREVIEW) as preview:
        number.fill("2.5")
    assert api(page, "a.doc().flows.sc_stretch.nodes.at(-1).n") == 2
    assert preview.value.status == 200, preview.value.text()
    number.fill("")
    assert (
        api(page, "a.doc().flows.sc_stretch.nodes.at(-1).n") == ""
    )  # incomplete: the server's check names the node


def test_a_new_score_action_gets_a_random_id_and_deleting_it_names_the_stages_it_is_shared_with(
    designer,
):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    with page.expect_response(PREVIEW) as preview:
        add_node(panel, "Add N")
    preview.value.finished()  # the answer replaces the page's data: set the other stages after it
    node_id = api(page, "a.doc().flows.sc_stretch.nodes.at(-1).id")
    api(
        page,
        f"(a.data().shared_with = ['Line Entry', 'Line Final'], a.select(null), a.select({{t: 'node', id: 'sc_stretch:{node_id}'}}), 0)",
    )
    assert re.fullmatch(r"s[0-9a-z]{6}", node_id)
    expect(panel.locator(".fw-insp .jd-shared")).to_have_text(
        "Shared with: Line Entry, Line Final. Changing this changes it for them too."
    )
    count = api(page, "a.doc().flows.sc_stretch.nodes.length")
    panel.get_by_role("button", name="Delete node").click()
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("Removes this score action from Line Entry, Line Final too.")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    assert api(page, "a.doc().flows.sc_stretch.nodes.length") == count  # cancelling keeps the node
    panel.get_by_role("button", name="Delete node").click()
    dialog.get_by_role("button", name="Delete the score action").click()
    assert api(page, "a.doc().flows.sc_stretch.nodes.length") == count - 1


def test_deleting_a_node_nobody_shares_asks_nothing(designer):
    page = designer
    panel = flow_tab(page)
    pick_flow(panel, "Group · Stretch")
    add_node(panel, "Add N")
    count = api(page, "a.doc().flows.sc_stretch.nodes.length")
    panel.get_by_role("button", name="Delete node").click()
    assert api(page, "a.doc().flows.sc_stretch.nodes.length") == count - 1


EVIL = 'x"><img src=x onerror="window.__xss = 1">'


@pytest.mark.console_errors_ok("the server refuses an id with markup: the preview is a 400")
def test_an_id_with_markup_is_escaped_in_the_flow_and_blocks_tabs(designer):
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
    expect(
        panel.locator(".fw-insp").get_by_text("Once for the whole run", exact=False).first
    ).to_be_visible()
    page.evaluate("(evil) => window.RCJDesigner.App.api.select({t: 'blk', id: evil})", EVIL)
    expect(
        page.locator("#jd-panel-blocks .bk-insp").get_by_label("Label", exact=True)
    ).to_have_value("Evil block")
    assert page.evaluate("() => window.__xss === undefined")
    assert page.locator("#jd-panel-flow img[src=x], #jd-panel-blocks img[src=x]").count() == 0
