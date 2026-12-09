"""Browser checks for the rule graph editor."""

import json
import re

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.constants import RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRun
from rescue.rules import library
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from tests.browser import rule_graph as rg

# The smoke stage uses Rescue Line 2026, whose two unbound inputs ("Stretch from last checkpoint",
# "Time") are notes until the map builder / judge screen bind them.
LINE_2026_NOTES = "2 problems"


def test_the_problem_list_follows_the_draft(host_page, smoke):
    page = host_page
    rule_set = rg.open_editor(page, smoke)
    problems = page.get_by_role("list", name="Problems")
    expect(page.locator("#rg-problem-count")).to_have_text(LINE_2026_NOTES)
    # Cut every wire: the Final score has nothing feeding it.
    page.evaluate("RuleGraph.update((g) => { g.links = []; })")
    expect(problems.get_by_role("button", name="Final score", exact=False).first).to_be_visible()
    expect(page.locator("#rg-problem-count")).not_to_have_text(LINE_2026_NOTES)
    # An input nobody linked to a judge field is a note, listed after the errors.
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.push({id: RuleGraph.newId("n"), type: "tick", label: "Loose tick",
                          settings: {}, pos: {x: 10, y: 10}});
        })"""
    )
    # Line 2026 already has two such notes (its unbound inputs): the loose tick is the third.
    note = problems.locator(
        "li[data-level=note]", has_text=re.compile("Loose tick.*is not linked to")
    )
    expect(note).to_have_count(1)
    expect(note).to_contain_text("is not linked to")
    levels = page.eval_on_selector_all("#rg-problems li", "els => els.map(e => e.dataset.level)")
    assert levels == sorted(levels, key=lambda level: level != "error")
    assert page.locator("#rg-graph").input_value() != ""
    rule_set.refresh_from_db()
    assert not any(n["label"] == "Loose tick" for n in rule_set.definition["nodes"])


def test_a_node_is_added_from_the_palette_with_the_keyboard(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    before = len(rg.graph(page)["nodes"])
    expect(page.locator("#rg-problem-count")).to_have_text(LINE_2026_NOTES)
    chip = page.get_by_role("button", name="Round", exact=True)
    chip.focus()
    page.keyboard.press("Enter")
    graph = rg.graph(page)
    assert len(graph["nodes"]) == before + 1
    added = graph["nodes"][-1]
    assert added["type"] == "round"
    assert "pos" in added
    node = page.locator(f"#rg-node-{added['id']}")
    expect(node).to_be_focused()
    expect(node).to_have_attribute("role", "group")
    expect(node).to_have_attribute("aria-label", re.compile(r"^Round, .*problem"))
    assert page.evaluate("RuleGraph.state.selection.id") == added["id"]
    # An unwired Round feeds nothing and misses its input: the list changes. Its two ports show at once.
    expect(node.locator(".rg-port")).to_have_count(2)
    expect(page.locator("#rg-problem-count")).not_to_have_text(LINE_2026_NOTES)
    expect(
        page.get_by_role("list", name="Problems")
        .get_by_role("button", name="Round", exact=False)
        .first
    ).to_be_visible()


def test_dragging_from_an_output_to_an_input_wires_two_nodes(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    (link,) = rg.graph(page)["links"]
    assert link["from"] == {"node": "a", "port": "value"}
    assert link["to"] == {"node": "b", "port": "in"}
    assert link["type"] == "number"
    expect(page.locator(f"#rg-link-{link['id']}")).to_have_attribute(
        "aria-label", "Link from Number to Round"
    )
    expect(page.locator(f"#rg-link-{link['id']}")).to_have_attribute("role", "button")
    # Dropping on the same node's input again is refused by the server: no second link.
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    expect(page.locator("#rg-hint")).to_contain_text("Already wired")
    assert len(rg.graph(page)["links"]) == 1


def test_a_refused_wire_says_why_and_adds_no_link(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "tick", 20, 40), ("c", "add", 330, 40)])
    # A yes / no cannot go into the number input of an Add.
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "c", "terms"))
    expect(page.locator("#rg-hint")).to_contain_text("cannot go into a number input")
    assert rg.graph(page)["links"] == []


def test_moving_a_node_only_changes_its_position(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    before = rg.graph(page)
    head = page.locator("#rg-node-final .rg-node-head")
    rg.show(page, "final")
    box = head.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 10)
    page.mouse.down()
    page.mouse.move(box["x"] + 50, box["y"] + 30, steps=4)
    page.mouse.move(box["x"] + 80, box["y"] + 50, steps=4)
    page.mouse.up()
    page.wait_for_function(
        "(old) => JSON.stringify(RuleGraph.state.graph.nodes.find((n) => n.id === 'final').pos) !== old",
        arg=json.dumps(next(n for n in before["nodes"] if n["id"] == "final")["pos"]),
    )
    after = rg.graph(page)
    assert after != before
    assert rg.stripped(after) == rg.stripped(before)
    # The server sees nothing to save, and no node is marked changed.
    expect(page.locator("[data-rg-changes]")).to_be_hidden()
    assert page.locator(".rg-node.rg-changed").count() == 0
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Nothing to save: there are no changes.")).to_be_visible()


def test_delete_removes_a_selected_node_and_its_links(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    link_id = rg.graph(page)["links"][0]["id"]
    # A link of its own: focus it and delete it, the nodes stay.
    page.locator(f"#rg-link-{link_id}").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.links.length === 0")
    assert {n["id"] for n in rg.graph(page)["nodes"]} == {"final", "a", "b"}
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 2")
    graph = rg.graph(page)
    assert {n["id"] for n in graph["nodes"]} == {"final", "b"}
    assert graph["links"] == []
    expect(page.locator("#rg-node-a")).to_have_count(0)
    expect(page.locator(".rg-link")).to_have_count(0)


def _on_link(page, action: str):
    """Click or double-click the middle of the first link: its path is a flat line, so Playwright
    finds no box to aim at."""
    x, y = page.evaluate(
        """() => {
            const p = document.querySelector(".rg-link-hit");
            const pt = p.getPointAtLength(p.getTotalLength() / 2).matrixTransform(p.getScreenCTM());
            return [pt.x, pt.y];
        }"""
    )
    getattr(page.mouse, action)(x, y)


def _two_nodes(page):
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    return page.locator("#rg-node-a .rg-node-head"), page.locator("#rg-node-b .rg-node-head")


def test_a_click_selects_a_node_without_opening_it_and_says_so(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    head_a.click()
    node = page.locator("#rg-node-a")
    expect(node).to_have_attribute("aria-current", "true")
    expect(node).to_have_attribute("aria-label", re.compile(r", selected$"))
    expect(node).to_have_class(re.compile(r"\bis-selected\b"))
    expect(page.locator("#rg-hint")).to_have_text(re.compile(r"^Selected "))
    expect(page.locator("#rg-dialog")).to_be_hidden()
    # A click on the empty canvas clears it.
    box = page.locator("#rg-canvas").bounding_box()
    page.mouse.click(box["x"] + box["width"] - 80, box["y"] + box["height"] - 80)
    expect(node).not_to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-hint")).to_have_text("Nothing selected.")
    assert page.evaluate("RuleGraph.state.selected.length") == 0


def test_a_click_selects_a_link_and_a_drag_does_not_select(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    link = page.locator(".rg-link").first
    expect(link).to_have_attribute("aria-pressed", "false")
    _on_link(page, "click")
    expect(link).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#rg-dialog")).to_be_hidden()
    page.mouse.click(5, 5)  # off the canvas: nothing changes
    box = head_a.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 10)
    page.mouse.down()
    page.mouse.move(box["x"] + 20, box["y"] + 60, steps=4)
    page.mouse.up()
    # The drag moved the node and left the selection as it was.
    expect(link).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("RuleGraph.state.selected.map((i) => i.kind + i.id).join()").startswith(
        "link"
    )


def test_shift_click_adds_to_the_selection_and_delete_removes_both(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, head_b = _two_nodes(page)
    head_a.click()
    head_b.click(modifiers=["Shift"])
    expect(page.locator(".rg-node.is-selected")).to_have_count(2)
    expect(page.locator("#rg-hint")).to_have_text("Selected 2 items.")
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 1")
    assert [n["id"] for n in rg.graph(page)["nodes"]] == ["final"]
    # Undo puts both back.
    page.get_by_role("button", name="Undo").click()
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 3")


def test_undo_after_delete_puts_back_only_what_was_removed(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    head_a.click()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 2")
    page.evaluate(
        "RuleGraph.update((g) => { g.nodes.find((n) => n.id === 'b').label = 'Renamed after'; })"
    )
    page.get_by_role("button", name="Undo").click()
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 3")
    graph = rg.graph(page)
    assert {n["id"]: n["label"] for n in graph["nodes"]}["b"] == "Renamed after"
    assert [(link["from"]["node"], link["to"]["node"]) for link in graph["links"]] == [("a", "b")]


def test_delete_never_removes_the_final_score_node(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    page.locator("#rg-node-final .rg-node-head").click()
    page.keyboard.press("Delete")
    expect(page.locator("#rg-hint")).to_have_text("The final score node cannot be removed")
    assert {n["id"] for n in rg.graph(page)["nodes"]} == {"final", "a", "b"}
    head_a.click()
    page.locator("#rg-node-final .rg-node-head").click(modifiers=["Shift"])
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 2")
    assert {n["id"] for n in rg.graph(page)["nodes"]} == {"final", "b"}
    expect(page.locator("#rg-hint")).to_contain_text("The final score node cannot be removed")


def _far_canvas(page):
    """Two nodes and one far away (out of view at 100%)."""
    rg.bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("far", "number", 1700, 1100)]
    )


def _free_spot(page):
    """A point on the empty canvas."""
    box = page.locator("#rg-canvas").bounding_box()
    return box["x"] + box["width"] - 120, box["y"] + box["height"] - 120


def _pan(page):
    """Where the graph's corner is: a pan moves it, a canvas that scrolled would not."""
    view = rg.view(page)
    return [view["x"], view["y"]]


def test_a_left_drag_on_the_empty_canvas_pans_and_keeps_the_selection(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    _far_canvas(page)
    head_a.click()
    x, y = _free_spot(page)
    canvas = page.locator("#rg-canvas")
    assert canvas.evaluate("(c) => getComputedStyle(c).cursor") == "grab"
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 60, y - 40, steps=4)
    assert canvas.evaluate("(c) => getComputedStyle(c).cursor") == "grabbing"
    page.mouse.move(x - 120, y - 80, steps=4)
    page.mouse.up()
    left, top = _pan(page)
    assert left <= -100 and top <= -60
    # The canvas is a viewport: it has nothing to scroll.
    assert canvas.evaluate(
        "(c) => c.scrollWidth <= c.clientWidth && c.scrollHeight <= c.clientHeight"
    )
    expect(page.locator("#rg-node-a")).to_have_attribute("aria-current", "true")
    # A click without movement still clears the selection, and a small wobble is a click.
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 2, y + 1)
    page.mouse.up()
    expect(page.locator("#rg-node-a")).not_to_have_attribute("aria-current", "true")
    assert _pan(page) == [left, top]


def test_a_left_drag_on_a_node_still_moves_the_node_and_does_not_pan(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    _far_canvas(page)
    before = _pan(page)
    head_a.scroll_into_view_if_needed()
    box = head_a.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 10)
    page.mouse.down()
    page.mouse.move(box["x"] + 20, box["y"] + 70, steps=4)
    page.mouse.up()
    assert _pan(page) == before
    pos = {n["id"]: n["pos"] for n in rg.graph(page)["nodes"]}
    assert pos["a"]["y"] > 40


def test_a_middle_drag_pans_from_over_a_node_and_moves_nothing(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    _far_canvas(page)
    page.evaluate(
        "document.addEventListener('mousedown', (e) => { window.__middleDown = e.defaultPrevented; })"
    )
    positions = {n["id"]: n["pos"] for n in rg.graph(page)["nodes"]}
    head_a.scroll_into_view_if_needed()
    box = head_a.bounding_box()
    x, y = box["x"] + 20, box["y"] + 10
    page.mouse.move(x, y)
    page.mouse.down(button="middle")
    page.mouse.move(x - 60, y - 40, steps=4)
    page.mouse.move(x - 120, y - 80, steps=4)
    page.mouse.up(button="middle")
    left, top = _pan(page)
    assert left <= -100 and top <= -60
    assert page.evaluate("window.__middleDown") is True  # no browser autoscroll
    assert {n["id"]: n["pos"] for n in rg.graph(page)["nodes"]} == positions
    expect(page.locator("#rg-dialog")).to_be_hidden()
    expect(page.locator("#rg-node-a")).not_to_have_attribute("aria-current", "true")


def test_a_double_click_opens_the_pop_up_of_a_node_and_of_a_link(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    head_a, _ = _two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    dialog = page.locator("#rg-dialog")
    head_a.dblclick()
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text(
        page.evaluate("RuleGraph.palette.types.number.label")
    )
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    _on_link(page, "dblclick")
    expect(dialog).to_be_visible()


def test_the_canvas_size_is_kept_across_reloads_and_resets(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    # The browser's resize handle sets the inline size; set it the same way.
    page.evaluate(
        "() => { const c = document.getElementById('rg-canvas'); c.style.width = '640px'; c.style.height = '420px'; }"
    )
    page.wait_for_function("localStorage.getItem('rcj:rule-graph:size') !== null")
    page.reload()
    page.wait_for_function("window.RuleGraph")
    canvas = page.locator("#rg-canvas")
    expect(canvas).to_have_css("height", "420px")
    expect(canvas).to_have_css("width", "640px")
    page.get_by_role("button", name="Default size").click()
    assert page.evaluate("localStorage.getItem('rcj:rule-graph:size')") is None
    assert page.evaluate("document.getElementById('rg-canvas').style.height") == ""
    page.reload()
    page.wait_for_function("window.RuleGraph")
    assert page.evaluate("document.getElementById('rg-canvas').style.height") == ""


def _widths(page):
    return page.evaluate(
        """() => ({
            workspace: document.querySelector('.rg-workspace').getBoundingClientRect().width,
            page: document.getElementById('rule-editor-form').clientWidth,
            overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        })"""
    )


def test_the_editor_widens_to_the_window_and_resets(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1920, "height": 1000})
    rg.open_editor(page, smoke)
    normal = _widths(page)
    assert normal["workspace"] == normal["page"]
    page.get_by_role("button", name="Full width").click()
    wide = _widths(page)
    assert wide["workspace"] > normal["page"] + 100
    assert wide["overflow"] == 0
    page.wait_for_function("localStorage.getItem('rcj:rule-graph:size') !== null")
    page.reload()
    page.wait_for_function("window.RuleGraph")
    assert _widths(page)["workspace"] == wide["workspace"]
    # A narrower window clamps the widened editor to it: no sideways page scroll.
    page.set_viewport_size({"width": 800, "height": 900})
    small = _widths(page)
    assert small["overflow"] == 0
    assert small["workspace"] <= 800
    page.set_viewport_size({"width": 1920, "height": 1000})
    page.get_by_role("button", name="Default size").click()
    assert _widths(page)["workspace"] == normal["page"]
    assert page.evaluate("localStorage.getItem('rcj:rule-graph:size')") is None


def test_dragging_the_canvas_wider_than_the_card_widens_the_card(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1920, "height": 1000})
    rg.open_editor(page, smoke)
    normal = _widths(page)
    # The browser's resize handle sets the inline width; set it the same way.
    page.evaluate("document.getElementById('rg-canvas').style.width = '1300px'")
    page.wait_for_function(
        f"document.querySelector('.rg-workspace').getBoundingClientRect().width > {normal['page'] + 100}"
    )
    assert _widths(page)["overflow"] == 0
    # The card now gives the canvas that width, so it takes the card's width again.
    assert page.evaluate("document.getElementById('rg-canvas').style.width") == ""
    page.wait_for_function("(JSON.parse(localStorage.getItem('rcj:rule-graph:size')) || {}).ww > 0")
    page.get_by_role("button", name="Default size").click()
    assert _widths(page)["workspace"] == normal["page"]


def _loose_number(page):
    """A Number with no value, on a bare canvas, once the server has described its ports."""
    rg.bare_canvas(page, [("c1", "number", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            const node = g.nodes.find((n) => n.id === "c1");
            node.label = "Cap";
            node.settings = {};
        })"""
    )
    expect(page.get_by_role("list", name="Problems").get_by_text("needs a number")).to_be_visible()


def test_a_node_pop_up_edits_its_values_and_shows_a_problem_under_its_field(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _loose_number(page)
    page.locator("#rg-node-c1").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text("Number")
    expect(dialog.locator('[data-field="value"] [data-field-error]')).to_contain_text(
        "needs a number"
    )
    field = dialog.get_by_label("Number", exact=True)
    expect(field).to_be_focused()
    field.fill("100")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "c1")["value"] == "100"
    expect(page.get_by_role("list", name="Problems").get_by_text("needs a number")).to_have_count(0)


def test_seven_decimals_are_refused_inside_the_pop_up(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("f1", "number", 20, 40)])
    before = rg.settings(page, "f1")
    dialog = rg.open_pop_up(page, "f1")
    dialog.get_by_label("Number", exact=True).fill("1.1234567")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator('[data-field="value"] [data-field-error]')).to_contain_text(
        "more than 6 decimals"
    )
    expect(dialog).to_be_visible()
    assert rg.settings(page, "f1") == before
    dialog.get_by_label("Number", exact=True).fill("1.4")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "f1")["value"] == "1.4"


def test_connect_to_wires_two_nodes_without_a_mouse(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    block = dialog.locator('[data-connect-block][data-direction="to"][data-port="value"]')

    def picked():
        return block.evaluate(
            "b => (b.querySelector('input[type=radio]:checked') || {}).value || ''"
        )

    block.locator("[data-pl-pop-btn]").focus()
    page.keyboard.press("Enter")
    for _ in range(8):
        if picked() == "b/in":
            break
        page.keyboard.press("ArrowDown")
    assert picked() == "b/in"
    block.get_by_role("button", name="Connect", exact=True).focus()
    page.keyboard.press("Enter")
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    (link,) = rg.graph(page)["links"]
    assert link["from"] == {"node": "a", "port": "value"}
    assert link["to"] == {"node": "b", "port": "in"}
    assert link["type"] == "number"
    expect(dialog.locator(f'[data-wire="{link["id"]}"]')).to_be_visible()
    # The wire can be taken back from the same pop-up, with the keyboard.
    dialog.locator("[data-rg-unlink]").focus()
    page.keyboard.press("Enter")
    page.wait_for_function("RuleGraph.state.graph.links.length === 0")


def test_a_problem_list_entry_opens_the_node_it_names(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _loose_number(page)
    entry = page.get_by_role("list", name="Problems").get_by_role(
        "button", name=re.compile("needs a number")
    )
    entry.focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text("Number")
    expect(dialog.get_by_label("Number", exact=True)).to_be_focused()


def test_escape_closes_the_pop_up_and_returns_focus_to_the_node(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _loose_number(page)
    page.locator("#rg-node-c1").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-node-c1")).to_be_focused()


def test_a_pop_up_opened_right_after_escape_is_not_emptied_by_the_late_close_event(
    host_page, smoke
):
    page = host_page
    rg.open_editor(page, smoke)
    _two_nodes(page)
    dialog = rg.open_pop_up(page, "a")
    # One task, as a script or a very fast hand: close (the `close` event is queued for a frame
    # later), focus the other node, Enter.
    page.evaluate(
        """() => {
            document.getElementById("rg-dialog").requestClose();
            const b = document.getElementById("rg-node-b");
            b.focus();
            b.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
        }"""
    )
    expect(dialog.locator('form[data-node="b"]')).to_be_visible()
    page.wait_for_timeout(300)  # past the late close event
    expect(dialog.locator('form[data-node="b"]')).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-node-b")).to_be_focused()


def test_open_link_in_a_node_pop_up_opens_the_link_and_selects_it(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    link_id = rg.graph(page)["links"][0]["id"]
    dialog = rg.open_pop_up(page, "a")
    dialog.get_by_role("button", name="Open link").click()
    expect(dialog.locator(f'form[data-link="{link_id}"]')).to_be_visible()
    page.wait_for_timeout(300)  # past the late close event
    expect(dialog.locator(f'form[data-link="{link_id}"]')).to_be_visible()
    assert page.evaluate("RuleGraph.state.selected") == [{"kind": "link", "id": link_id}]
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator(f"#rg-link-{link_id}")).to_be_focused()
    assert page.evaluate("RuleGraph.state.selected") == [{"kind": "link", "id": link_id}]


def test_a_late_apply_answer_updates_the_draft_but_leaves_a_newer_pop_up_open(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _two_nodes(page)
    held = []
    page.route(
        "**/rules/**",
        lambda route: (
            held.append(route)
            if "action=apply" in (route.request.post_data or "")
            else route.continue_()
        ),
    )
    dialog = rg.open_pop_up(page, "a")
    dialog.get_by_label("Number", exact=True).fill("7")
    dialog.get_by_role("button", name="Apply").click()
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(100)
    assert held, "the apply request was never sent"
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    rg.open_pop_up(page, "b")
    held[0].continue_()
    page.wait_for_function(
        "RuleGraph.state.graph.nodes.find((n) => n.id === 'a').settings.value === '7'"
    )
    page.wait_for_timeout(300)
    expect(dialog.locator('form[data-node="b"]')).to_be_visible()


def _simulation_stage(smoke):
    library.load_bundled()
    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RSC")
    return _run_stage(league=league, stage_type=RESCUE_STAGE_TYPE_SIMULATION)


def _judge_a_run(page, smoke, stage, *, score: int, minutes: int, seconds: int) -> RescueRun:
    run = RescueRunFactory(
        stage=stage,
        map=None,
        field=RescueFieldFactory(tournament=smoke.tournament),
        status=RescueRun.Status.PENDING,
    )
    page.goto(
        reverse(
            "rescue:stage_run_judge_simulation",
            kwargs={
                "slug": smoke.tournament.slug,
                "abbrev": "RSC",
                "pk": stage.pk,
                "run_pk": run.pk,
            },
        )
    )
    page.get_by_label("Score", exact=True).fill(str(score))
    page.get_by_label("Minutes").fill(str(minutes))
    page.get_by_label("Seconds").fill(str(seconds))
    page.get_by_role("button", name="Finish & Save").click()
    page.wait_for_url(re.compile(r"/runs/"))
    run.refresh_from_db()
    return run


def test_build_a_simulation_rule_set_from_nothing_fix_a_problem_save_and_judge_a_run(
    host_page, smoke
):
    """A new rule set has no judge fields: a palette Count node has no ``binds`` (the judge
    screen field it reads), so a run could not feed it. The test therefore copies the stage's
    "Rescue Simulation 2026" rules, whose Score and Time inputs keep ``sim.score`` and ``sim.time``,
    cuts the wires from its "One point per score point" and Time nodes to the Final score, and
    builds the rest from the palette and the pop-ups (a Lowest of the score and a Number 100, then
    every wire)."""
    page = host_page
    stage = _simulation_stage(smoke)
    old = rule_set_for(stage)
    rules = reverse(
        "rescue:stage_rules",
        kwargs={"slug": smoke.tournament.slug, "abbrev": "RSC", "pk": stage.pk},
    )
    page.goto(rules + "?tab=templates")
    page.locator(f'tr[data-rule-set="{old.pk}"]').get_by_role(
        "button", name="Copy", exact=True
    ).click()
    expect(page.get_by_text("Copied as")).to_be_visible()
    copy = RescueRuleSet.objects.exclude(pk=old.pk).get(tournament=smoke.tournament)
    assert {n["binds"] for n in copy.definition["nodes"] if n.get("binds")} == {
        "sim.score",
        "sim.time",
    }
    page.locator(f'tr[data-rule-set="{copy.pk}"]').get_by_role("link", name="Edit").click()
    page.wait_for_function("window.RuleGraph")
    # Cut the two wires into the Final score, one with the keyboard.
    for link in [lk for lk in rg.graph(page)["links"] if lk["to"]["node"] == "final"]:
        page.locator(f"#rg-link-{link['id']}").focus()
        page.keyboard.press("Delete")
    page.wait_for_function(
        "RuleGraph.state.graph.links.length === 2"
    )  # the Score's two into Multiply
    problems = page.get_by_role("list", name="Problems")
    expect(problems.get_by_text("Final score” needs a link").first).to_be_visible()
    # A Lowest and a Number from the palette: nothing leads into them or out of them yet.
    page.get_by_role("button", name="Lowest", exact=True).focus()
    page.keyboard.press("Enter")
    lowest = rg.graph(page)["nodes"][-1]["id"]
    page.get_by_role("button", name="Number", exact=True).focus()
    page.keyboard.press("Enter")
    hundred = rg.graph(page)["nodes"][-1]["id"]
    assert rg.settings(page, hundred)["value"] != "100"
    page.wait_for_function(f"(RuleGraph.state.ports[{lowest!r}] || []).length > 0")
    expect(problems.get_by_text("does not lead to the Final score").first).to_be_visible()
    rg.connect(page, "pp_score.out", "out", f"{lowest}/values")
    rg.connect(page, hundred, "value", f"{lowest}/values")
    rg.connect(page, lowest, "out", "final/score")
    rg.connect(page, "in_time", "time", "final/time")
    # The 100 is typed in the Number's own pop-up.
    dialog = rg.open_pop_up(page, hundred)
    dialog.get_by_label("Number", exact=True).fill("100")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-problem-count")).to_have_text("No problems")
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved.").first).to_be_visible()
    copy.refresh_from_db()
    assert any(
        n["type"] == "number" and n["settings"]["value"] == "100" for n in copy.definition["nodes"]
    )
    page.goto(rules + "?tab=templates")
    page.locator(f'tr[data-rule-set="{copy.pk}"]').get_by_role(
        "button", name="Use for this stage"
    ).click()
    expect(page.get_by_text("now scores with")).to_be_visible()
    run = _judge_a_run(page, smoke, stage, score=140, minutes=5, seconds=3)
    assert run.score == 100
    assert run.time_seconds == 303


def test_a_new_input_with_no_binds_is_a_note_and_stays_empty_during_a_run(host_page, smoke):
    page = host_page
    stage = _simulation_stage(smoke)
    rule_set = rule_set_for(stage)
    page.goto(
        reverse(
            "rescue:rule_set_edit",
            kwargs={
                "slug": smoke.tournament.slug,
                "abbrev": "RSC",
                "pk": stage.pk,
                "rule_set": rule_set.pk,
            },
        )
    )
    page.wait_for_function("window.RuleGraph")
    page.get_by_role("button", name="Tick", exact=True).focus()
    page.keyboard.press("Enter")
    tick = rg.graph(page)["nodes"][-1]
    assert "binds" not in tick or not tick["binds"]
    note = page.get_by_role("list", name="Problems").locator(
        "li[data-level=note]", has_text="always scores its default"
    )
    expect(note).to_have_count(1)
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved.").first).to_be_visible()
    run = _judge_a_run(page, smoke, stage, score=140, minutes=5, seconds=3)
    assert run.score == 140
    assert run.judge_log["breakdown"]


# What a pop-up must not do: clip a value, scroll sideways, or run off the screen.
_CLIPPED = """() => {
    const dialog = document.querySelector("#rg-dialog");
    const box = dialog.getBoundingClientRect();
    const bad = [];
    if (document.documentElement.scrollWidth > innerWidth) bad.push("the page scrolls sideways");
    if (dialog.scrollWidth > dialog.clientWidth) bad.push("the pop-up scrolls sideways");
    if (box.left < 0 || box.right > innerWidth + 1 || box.height > innerHeight + 1) bad.push("the pop-up leaves the window");
    for (const el of dialog.querySelectorAll("*")) {
        const style = getComputedStyle(el);
        if (el.closest("[hidden]") || style.display === "none" || el.clientWidth === 0) continue;
        if (el.matches(".visually-hidden") || el.closest(".visually-hidden")) continue;
        const cuts = el.tagName === "INPUT" || style.textOverflow === "ellipsis" || style.overflowX !== "visible";
        if (cuts && el.scrollWidth > el.clientWidth + 1)
            bad.push(`${el.tagName} ${el.name || el.className} «${(el.value || el.textContent).trim().slice(0, 30)}»`);
    }
    return bad;
}"""


def _long_values_canvas(page):
    rg.bare_canvas(
        page,
        [
            ("c1", "number", 20, 40),
            ("l1", "list", 20, 160),
            ("t1", "lookup", 20, 280),
            ("k1", "compare", 20, 400),
        ],
    )
    page.evaluate(
        """() => RuleGraph.update((g) => {
            const by = (id) => g.nodes.find((n) => n.id === id);
            by("c1").label = "Highest score a team can reach";
            by("c1").settings.value = "-123456.123456";
            by("l1").settings.fields = [
              {key: "stretch_between_checkpoints", label: "Stretch between two checkpoints", kind: "number", min: -123456, max: 999999},
              {key: "kind", label: "Live or dead victim", kind: "choice", options: [
                {key: "live", label: "A live victim in the green zone"}, {key: "dead", label: "A dead victim in the red zone"}]},
            ];
            by("t1").settings.values = ["-123456.123456", "20", "7.25", "0"];
            by("k1").settings.op = "gte";
        })"""
    )


@pytest.mark.parametrize("width", [1280, 390])
def test_every_pop_up_field_shows_its_whole_value(host_page, smoke, width):
    page = host_page
    page.set_viewport_size({"width": width, "height": 844})
    rg.open_editor(page, smoke)
    _long_values_canvas(page)
    for node_id in ("c1", "l1", "t1", "k1"):
        dialog = rg.open_pop_up(page, node_id)
        assert page.evaluate(_CLIPPED) == [], node_id
        if node_id == "c1":
            assert dialog.get_by_label("Number", exact=True).input_value() == "-123456.123456"
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()


def test_the_node_face_shows_the_main_setting_without_changing_the_node_size(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(
        page, [("t1", "time", 20, 40), ("p1", "number", 300, 40), ("r1", "round", 20, 200)]
    )
    time_node, number = page.locator("#rg-node-t1"), page.locator("#rg-node-p1")
    # A Time with no limit has no line; with one it gets a line and keeps its size.
    expect(time_node.locator(".rg-node-sum")).to_have_count(0)
    before = time_node.bounding_box()
    page.evaluate(
        "() => RuleGraph.update((g) => { g.nodes.find((n) => n.id === 't1').settings.limit = 540; })"
    )
    expect(time_node.locator(".rg-node-sum")).to_have_text("\u2264 540 s")
    after = time_node.bounding_box()
    assert (before["width"], before["height"]) == (after["width"], after["height"])
    # A Number says its value, a Round says "half up", and the name read aloud has the line.
    page.evaluate(
        "() => RuleGraph.update((g) => { g.nodes.find((n) => n.id === 'p1').settings.value = '1.4'; })"
    )
    expect(number.locator(".rg-node-sum")).to_have_text("1.4")
    expect(page.locator("#rg-node-r1 .rg-node-sum")).to_have_text("half up")
    expect(number).to_have_attribute("aria-label", re.compile(r"Number, Number, 1\.4, "))
    expect(number).to_have_attribute("title", re.compile(r"1\.4"))
    # The line follows an edit made in the pop-up.
    dialog = rg.open_pop_up(page, "p1")
    dialog.get_by_label("Number", exact=True).fill("25")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    expect(number.locator(".rg-node-sum")).to_have_text("25")


def test_a_bundled_graph_opens_with_no_node_on_another(host_page, smoke):
    """The first load of the 60-node Line 2026 graph: every node has room."""
    page = host_page
    rg.open_editor(page, smoke)
    assert page.locator(".rg-node").count() >= 60
    boxes = page.eval_on_selector_all(
        ".rg-node",
        "els => els.map((e) => [e.id, e.offsetLeft, e.offsetTop, e.offsetWidth, e.offsetHeight])",
    )
    touching = [
        (a[0], b[0])
        for i, a in enumerate(boxes)
        for b in boxes[i + 1 :]
        if a[1] < b[1] + b[3] and b[1] < a[1] + a[3] and a[2] < b[2] + b[4] and b[2] < a[2] + a[4]
    ]
    assert touching == []


def test_a_bundled_graph_keeps_every_node_head_at_one_height(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    lines = page.eval_on_selector_all(
        ".rg-node", "els => els.filter((e) => e.querySelector('.rg-node-sum')).length"
    )
    heads = page.eval_on_selector_all(
        ".rg-node-head", "els => [...new Set(els.map((e) => e.offsetHeight))]"
    )
    assert lines > 0
    assert len(heads) == 1
