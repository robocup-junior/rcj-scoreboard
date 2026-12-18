"""Browser checks for the rule graph editor."""

import json
import re

import pytest
from playwright.sync_api import expect

from tests.browser import rule_graph as rg


def test_the_problem_list_follows_the_draft(host_page, smoke):
    page = host_page
    rule_set = rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("n", "number", 20, 40)])
    problems = page.get_by_role("list", name="Problems")
    # Nothing feeds the Final score.
    expect(problems.get_by_role("button", name="Final score", exact=False).first).to_be_visible()
    # An input nobody linked to a judge field is a note, listed after the errors (added first, so the server lists it first).
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.unshift({id: RuleGraph.newId("n"), type: "tick", label: "Loose tick",
                          settings: {}, pos: {x: 10, y: 10}});
        })"""
    )
    note = problems.locator(
        "li[data-level=note]", has_text=re.compile("Loose tick.*is not linked to")
    )
    expect(note).to_have_count(1)
    levels = page.eval_on_selector_all("#rg-problems li", "els => els.map(e => e.dataset.level)")
    assert levels == sorted(levels, key=lambda level: level != "error")
    assert page.locator("#rg-graph").input_value() != ""
    rule_set.refresh_from_db()
    assert not any(n["label"] == "Loose tick" for n in rule_set.definition["nodes"])


def test_problems_can_remove_stored_links_with_missing_ports(host_page, smoke):
    """Repair both ends through the initial Problems card and the live check after removal."""
    page = host_page
    rule_set = rg.open_editor(page, smoke)
    original = rg.stripped(rule_set.definition)
    links = rule_set.definition["links"]
    for end in ("from", "to"):
        links.append({**links[0], "id": f"old_{end}", end: {**links[0][end], "port": "gone"}})
    rule_set.save()
    page.reload()

    remove = page.get_by_role("list", name="Problems").get_by_role("button", name="Remove link")
    for remaining in (2, 1):
        expect(remove).to_have_count(remaining)
        remove.first.click()
        page.locator(".rcj-dialog").get_by_role("button", name="Remove link").click()
    expect(remove).to_have_count(0)
    page.get_by_role("button", name="Save", exact=True).click()
    rule_set.refresh_from_db()
    assert rg.stripped(rule_set.definition) == original


def test_a_node_is_added_from_the_palette_with_the_keyboard(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    before = len(rg.graph(page)["nodes"])
    problem_count = page.locator("#rg-problem-count").inner_text()
    rg.palette_row(page, "Round").focus()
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
    expect(page.locator("#rg-problem-count")).not_to_have_text(problem_count)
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
    head.scroll_into_view_if_needed()  # the legend under the palette pushes the canvas down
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


def _on_link(page, action: str, along: float = 0.5):
    """Click or double-click the first link, ``along`` its length (the middle by default; a selected link
    has its cross there): its path is a flat line, so Playwright finds no box to aim at."""
    x, y = page.evaluate(
        """(along) => {
            const p = document.querySelector(".rg-link-hit");
            const pt = p.getPointAtLength(p.getTotalLength() * along).matrixTransform(p.getScreenCTM());
            return [pt.x, pt.y];
        }""",
        along,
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


def test_a_selected_link_has_a_cross_that_removes_it_at_once(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    expect(page.locator(".rg-link-x")).to_have_count(0)
    _on_link(page, "click")
    page.locator(".rg-link-x").click()
    assert rg.graph(page)["links"] == []  # at once: the click handler removes it
    expect(page.locator(".rg-link-x")).to_have_count(0)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    page.locator(".rg-link").first.focus()  # Tab lands here; focus selects
    expect(page.locator(".rg-link-x")).to_have_count(1)


def test_ports_show_one_or_many_and_empty_linked_or_full_without_colour(host_page, smoke):
    """The shape of a port says how many links it takes (dot: one, slot: several), its fill whether
    anything is linked, and the stem whether it has room: a JS-only drawing rule."""
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("p", "add", 330, 140)])
    a_out, b_in, p_in = (
        page.locator(f'#rg-node-{n} .rg-port[data-port="{q}"]')
        for n, q in (("a", "value"), ("b", "in"), ("p", "terms"))
    )
    for port, kind in ((a_out, "is-many"), (b_in, "is-one"), (p_in, "is-many")):
        expect(port).to_have_class(re.compile(rf"\b{kind}\b"))
        expect(port.locator(".rg-stem")).to_have_count(1)  # nothing linked: room, stem on the dot
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "p", "terms"))
    for port, room in ((b_in, 0), (p_in, 1), (a_out, 1)):
        expect(port).to_have_class(re.compile(r"\bis-linked\b"))
        expect(port.locator(".rg-stem")).to_have_count(room)  # a full port has no pin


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
    expect(dialog.locator("[data-connections], [data-connect-block]")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    _on_link(page, "dblclick", 0.3)
    expect(dialog).to_be_visible()


def test_a_double_click_on_the_middle_of_a_selected_link_opens_it_and_keeps_it(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    _two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    _on_link(page, "click")
    expect(page.locator(".rg-link-x")).to_have_count(1)  # selected: its cross sits past the middle
    _on_link(page, "dblclick")
    expect(page.locator("#rg-dialog form[data-kind=link]")).to_be_visible()
    assert len(rg.graph(page)["links"]) == 1


def test_the_canvas_height_is_kept_across_reloads_and_resets(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    # The browser's resize handle sets the inline height; set it the same way.
    page.evaluate("document.getElementById('rg-canvas').style.height = '420px'")
    page.wait_for_function("localStorage.getItem('rcj:rule-graph:size:2') !== null")
    page.reload()
    page.wait_for_function("window.RuleGraph")
    expect(page.locator("#rg-canvas")).to_have_css("height", "420px")
    page.get_by_role("button", name="Default size").click()
    assert page.evaluate("localStorage.getItem('rcj:rule-graph:size:2')") is None
    assert page.evaluate("document.getElementById('rg-canvas').style.height") == ""
    page.reload()
    page.wait_for_function("window.RuleGraph")
    assert page.evaluate("document.getElementById('rg-canvas').style.height") == ""


def test_the_editor_card_is_as_wide_as_the_page_and_never_wider(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1920, "height": 1000})
    rg.open_editor(page, smoke)

    def widths():
        return page.evaluate(
            """() => ({
                card: document.getElementById('rg-canvas-card').getBoundingClientRect().width,
                page: document.getElementById('rule-editor-form').clientWidth,
                canvas: document.getElementById('rg-canvas').getBoundingClientRect().width,
                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            })"""
        )

    wide = widths()
    assert wide["card"] == wide["page"] and wide["overflow"] == 0
    assert wide["canvas"] <= wide["card"]
    page.set_viewport_size({"width": 800, "height": 900})  # a narrow window: still the page's width
    small = widths()
    assert small["card"] == small["page"] and small["overflow"] == 0


def test_the_problems_card_exists_only_while_there_is_a_problem(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    card = page.locator("#rg-problems-card")
    jump = page.get_by_role("button", name=re.compile("problem"))
    rg.bare_canvas(page, [("n", "number", 20, 40)])  # nothing feeds the Final score
    expect(card).to_be_visible()
    expect(jump).to_be_enabled()
    jump.click()
    expect(page.get_by_role("list", name="Problems")).to_be_focused()
    page.evaluate(
        """() => RuleGraph.update((g) => {
            const final = g.nodes.find((n) => n.type === "final");
            g.nodes = g.nodes.filter((n) => n.type === "final");
            g.links = [];
            g.nodes.push({id: "n", type: "number", label: "One", settings: {value: "1"}, pos: {x: 20, y: 40}});
            g.links.push({id: "l1", type: "number", from: {node: "n", port: "value"}, to: {node: final.id, port: "score"}});
        })"""
    )
    expect(card).to_be_hidden()
    expect(page.locator("#rg-problem-count")).to_have_text("No problems")
    expect(page.get_by_role("button", name="No problems")).to_be_disabled()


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


def test_connect_wires_a_focused_node_with_the_keyboard_alone(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    button = page.locator("[data-rg-connect-selected]")
    expect(button).to_be_disabled()
    page.locator("#rg-node-a").focus()  # Tab lands here and selects it
    expect(button).to_be_enabled()
    page.keyboard.press("c")  # C on the focused node
    dialog = page.locator("#rg-dialog")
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


def test_shift_tab_from_a_node_to_connect_wires_that_node_not_the_first_one(host_page, smoke):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("c", "add", 330, 140)])
    page.locator("#rg-node-c").focus()  # Tab lands on a node and selects it
    button = page.locator("[data-rg-connect-selected]")
    for _ in range(40):
        page.keyboard.press("Shift+Tab")
        if page.evaluate("document.activeElement.hasAttribute('data-rg-connect-selected')"):
            break
    expect(button).to_be_focused()
    expect(button).to_have_attribute("aria-label", "Connect \u201cAdd\u201d")
    expect(page.locator("#rg-node-c")).to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-node-a")).not_to_have_attribute("aria-current", "true")
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog.locator("#rg-popup-title")).to_have_text("Connect \u201cAdd\u201d")


def _tab_out_of_the_canvas(page):
    for _ in range(60):
        page.keyboard.press("Shift+Tab")
        if page.evaluate("!document.activeElement.closest('[data-rg-canvas]')"):
            return
    raise AssertionError("focus never left the canvas")


def _select_one_node(page):
    page.locator("#rg-node-c").focus()  # focus selects it
    return {"c"}, "Add"


def _select_two_nodes(page):
    page.locator("#rg-node-a .rg-node-head").click()
    page.locator("#rg-node-b .rg-node-head").click(modifiers=["Shift"])
    # Focus is on b. The walk out passes a (already selected, so kept) and the Final score (which replaces the selection).
    return {"a", "b"}, "Round"


def _select_a_link(page):
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "c", "terms"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 2")
    second = rg.graph(page)["links"][1]["id"]
    page.locator(f"#rg-link-{second}").focus()  # the walk out passes the first link
    return {second}, None


@pytest.mark.parametrize(
    "select",
    [_select_one_node, _select_two_nodes, _select_a_link],
    ids=["node", "two-nodes", "link"],
)
def test_shift_tab_out_of_the_canvas_gives_back_the_selection_it_started_with(
    host_page, smoke, select
):
    """Slow (about 10 s each): the keyboard walks out of the canvas one Shift+Tab at a time, past every
    node and link in front of the one it started on, so the selection really changes on the way."""
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("c", "add", 330, 140)])
    ids, name = select(page)
    _tab_out_of_the_canvas(page)
    assert {i["id"] for i in page.evaluate("RuleGraph.state.selected")} == ids
    button = page.locator("[data-rg-connect-selected]")
    if name:  # a node is selected: Connect names the last one
        expect(button).to_have_attribute("aria-label", f"Connect \u201c{name}\u201d")
    else:
        expect(button).to_be_disabled()


@pytest.mark.parametrize(
    ("type_", "direction", "used", "target", "next_port"),
    [
        (
            "compare",
            "from",
            "b",
            "a/value",
            "result",
        ),  # "b" is gone: on to the next list, not back to "a"
        (
            "add",
            "to",
            "out",
            "final/score",
            "out",
        ),  # "out" stays and is not the first list: focus stays
    ],
)
def test_after_a_connect_focus_returns_to_the_pick_list_just_used(
    host_page, smoke, type_, direction, used, target, next_port
):
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("n", "not", 20, 140), ("c", type_, 330, 40)])
    page.locator("#rg-node-c").focus()
    page.keyboard.press("c")
    dialog = page.locator("#rg-dialog")
    block = dialog.locator(
        f'[data-connect-block][data-direction="{direction}"][data-port="{used}"]'
    )
    block.locator("[data-pl-pop-btn]").click()
    block.locator(f'input[type=radio][value="{target}"]').check()
    block.get_by_role("button", name="Connect", exact=True).click()
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    again = dialog.locator(f'[data-connect-block][data-port="{next_port}"]')
    expect(again.locator("button").first).to_be_focused()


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


def _bands(page, node_id, port_id):
    """The parts of a port from top to bottom: (color, "hollow" or "solid") for each kind of link."""
    return [
        tuple(band.rsplit(" ", 1))
        for band in page.evaluate(
            """([n, p]) => [...document.querySelectorAll(`#rg-node-${n} .rg-port[data-port="${p}"] .rg-dot rect`)]
                .map((r) => r.getAttribute("stroke") + (r.style.fill.startsWith("var") ? " hollow" : " solid"))""",
            [node_id, port_id],
        )
    ]


def _colors(page, kinds):
    return page.evaluate("(kinds) => kinds.map((k) => RuleGraph.palette.linkTypes[k].color)", kinds)


def _kinds_of(page, node_id, port_id):
    """What the server says the port can still take or give."""
    return page.evaluate(
        "([n, p]) => RuleGraph.state.ports[n].find((q) => q.id === p).kinds", [node_id, port_id]
    )


def test_an_open_port_is_split_by_kind_and_a_linked_one_takes_the_colors_of_its_links(
    host_page, smoke
):
    """Drawing only: one band per kind, hollow while open and solid once linked. Which kinds a port can take
    is pinned in rescue/tests/test_rules_graph_check.py; here the bands follow the server's answer."""
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("a", "number", 20, 40), ("p", "add", 330, 140)])
    page.evaluate(
        """() => RuleGraph.update((g) => g.nodes.push({id: "l", type: "list", label: "Rows", pos: {x: 20, y: 260},
            settings: {fields: [{key: "q", label: "Q", kind: "number"}]}}))"""
    )
    page.wait_for_function("'l' in RuleGraph.state.ports")
    open_kinds = _kinds_of(page, "p", "terms")
    assert len(open_kinds) > 1  # a port that takes more than one kind shows more than one part
    assert _bands(page, "p", "terms") == [(c, "hollow") for c in _colors(page, open_kinds)]
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "p", "terms"))
    rg.drag(page, rg.port(page, "l", "q"), rg.port(page, "p", "terms"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 2")
    # A slot holding links of two kinds has a part for each, solid.
    assert _bands(page, "p", "terms") == [
        (c, "solid") for c in _colors(page, ["number", "number_rows"])
    ]
    assert _bands(page, "l", "q") == [(c, "solid") for c in _colors(page, ["number_rows"])]


def test_the_parts_of_the_other_ports_are_redrawn_after_a_connect(host_page, smoke):
    """Drawing the server's new answer: after a link the node's open ports show the kinds it now sends."""
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(page, [("p", "add", 330, 140)])
    before = _bands(page, "p", "terms")
    old = _kinds_of(page, "p", "terms")
    rg.drag(page, rg.port(page, "p", "out"), rg.port(page, "final", "score"))
    page.wait_for_function(
        "([old]) => JSON.stringify(RuleGraph.state.ports.p.find((q) => q.id === 'terms').kinds) !== old",
        arg=[json.dumps(old)],
    )
    after = _bands(page, "p", "terms")
    assert after != before
    assert after == [(c, "hollow") for c in _colors(page, _kinds_of(page, "p", "terms"))]


def test_dragging_a_wire_rings_only_the_ports_that_can_take_its_kind_and_keeps_their_parts(
    host_page, smoke
):
    """Drag highlight is JS only: the ring follows the kinds the ports carry, whatever the type says."""
    page = host_page
    rg.open_editor(page, smoke)
    rg.bare_canvas(
        page,
        [
            ("a", "number", 20, 40),
            ("p", "add", 330, 40),
            ("n", "not", 330, 140),
            ("s", "sum", 330, 240),
        ],
    )
    source = rg.port(page, "a", "value")
    source.scroll_into_view_if_needed()
    start = source.bounding_box()
    page.mouse.move(start["x"] + 5, start["y"] + 5)
    page.mouse.down()
    page.mouse.move(start["x"] + 60, start["y"] + 60, steps=4)
    ringed = page.evaluate(
        "[...document.querySelectorAll('.rg-port.is-ok')].map((e) => e.dataset.node + '.' + e.dataset.port)"
    )
    assert "p.terms" in ringed  # a number goes into Add
    assert "n.in" not in ringed  # not into a yes / no input
    assert (
        "s.in" not in ringed
    )  # nor into a Sum, which takes numbers per row only (same type, other kind)
    assert _bands(page, "p", "terms")  # the parts stay drawn under the ring
    assert (
        page.evaluate(
            "getComputedStyle(document.querySelector('#rg-node-p .rg-port[data-port=terms] .rg-dot svg')).visibility"
        )
        == "visible"
    )
    page.mouse.up()
