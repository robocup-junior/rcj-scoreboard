"""Browser checks for the rule graph editor: problems, wiring, selection, pop-ups, keyboard and races.

One test per area, one editor page per test: each stage starts from `rg.bare_canvas`, which resets the draft,
the view, the selection and the undo steps, so the stages stay independent and a failure names its stage in the
traceback comment. The canvas as a viewport (zoom, pan, multi-select, duplicate, palette) is in
test_rescue_rule_graph_view.py."""

import json
import re

from playwright.sync_api import expect

from tests.browser import rule_graph as rg

NOTE = '[data-field="value"] [data-field-error]'


def test_reloads_keep_the_canvas_height_and_remove_stored_links_with_missing_ports(
    host_page, smoke
):
    page = host_page
    rule_set = rg.open_wide(page, smoke)
    original = rg.stripped(rule_set.definition)

    # Stage canvas height: kept across reloads until "Default size" resets it.
    # The browser's resize handle sets the inline height; set it the same way.
    page.evaluate("document.getElementById('rg-canvas').style.height = '420px'")
    page.wait_for_function(
        "(JSON.parse(localStorage.getItem('rcj:rule-graph:size:2')) || {}).h === 420"
    )
    page.reload()
    page.wait_for_function("window.RuleGraph")
    expect(page.locator("#rg-canvas")).to_have_css("height", "420px")
    page.get_by_role("button", name="Default size").click()
    assert page.evaluate("localStorage.getItem('rcj:rule-graph:size:2')") is None
    assert page.evaluate("document.getElementById('rg-canvas').style.height") == ""
    page.reload()
    page.wait_for_function("window.RuleGraph")
    assert page.evaluate("document.getElementById('rg-canvas').style.height") == ""

    # Stage stored links: repair both ends through the initial Problems card and the live check after removal.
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


def test_the_problem_list_and_card_follow_the_draft_and_the_card_fits_the_page(host_page, smoke):
    page = host_page
    rule_set = rg.open_wide(page, smoke)

    # Stage move: moving a node only changes its position, the server sees nothing to save.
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
    expect(page.locator("[data-rg-changes]")).to_be_hidden()
    assert page.locator(".rg-node.rg-changed").count() == 0
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Nothing to save: there are no changes.")).to_be_visible()
    page.wait_for_function("window.RuleGraph")  # Save reloaded the page: track the checks again
    page.evaluate(rg.TRACK_CHECKS)

    # Stage list: the problem list follows the draft, errors first, a note for an unlinked input.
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

    # Stage card: the card exists only while there is a problem; the jump button focuses the list.
    card = page.locator("#rg-problems-card")
    jump = page.get_by_role("button", name=re.compile("problem"))
    expect(card).to_be_visible()
    expect(jump).to_be_enabled()
    jump.click()
    expect(problems).to_be_focused()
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

    # Stage width (last: it changes the window): the card is as wide as the page and never wider.
    def widths():
        return page.evaluate(
            """() => ({
                card: document.getElementById('rg-canvas-card').getBoundingClientRect().width,
                page: document.getElementById('rule-editor-form').clientWidth,
                canvas: document.getElementById('rg-canvas').getBoundingClientRect().width,
                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            })"""
        )

    page.set_viewport_size({"width": 1920, "height": 1000})
    wide = widths()
    assert wide["card"] == wide["page"] and wide["overflow"] == 0
    assert wide["canvas"] <= wide["card"]
    page.set_viewport_size({"width": 800, "height": 900})  # a narrow window: still the page's width
    small = widths()
    assert small["card"] == small["page"] and small["overflow"] == 0


def test_selecting_deleting_undoing_and_opening_nodes_and_links(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)
    dialog = page.locator("#rg-dialog")
    undo = page.get_by_role("button", name="Undo")

    # Stage click node: selects without opening and says so; the empty canvas clears it.
    head_a, _ = rg.two_nodes(page)
    head_a.click()
    node = page.locator("#rg-node-a")
    expect(node).to_have_attribute("aria-current", "true")
    expect(node).to_have_attribute("aria-label", re.compile(r", selected$"))
    expect(node).to_have_class(re.compile(r"\bis-selected\b"))
    expect(page.locator("#rg-hint")).to_have_text(re.compile(r"^Selected "))
    expect(dialog).to_be_hidden()
    box = rg.canvas_box(page)
    page.mouse.click(box["x"] + box["width"] - 80, box["y"] + box["height"] - 80)
    expect(node).not_to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-hint")).to_have_text("Nothing selected.")
    assert page.evaluate("RuleGraph.state.selected.length") == 0

    # Stage click link: selects it, a drag of a node leaves the selection, the cross removes the link at once,
    # a focused link shows its cross.
    head_a, _ = rg.two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    link = page.locator(".rg-link").first
    expect(link).to_have_attribute("aria-pressed", "false")
    expect(page.locator(".rg-link-x")).to_have_count(0)
    rg.on_link(page, "click")
    expect(link).to_have_attribute("aria-pressed", "true")
    expect(dialog).to_be_hidden()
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
    page.locator(".rg-link-x").click()
    assert rg.graph(page)["links"] == []  # at once: the click handler removes it
    expect(page.locator(".rg-link-x")).to_have_count(0)
    rg.settled(page)  # the nodes are redrawn after the removal: measure them only then
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    page.locator(".rg-link").first.focus()  # Tab lands here; focus selects
    expect(page.locator(".rg-link-x")).to_have_count(1)

    # Stage double click: opens the pop-up of a node and of a link, also on the middle of a selected link.
    head_a, _ = rg.two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    head_a.dblclick()
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text(
        page.evaluate("RuleGraph.palette.types.number.label")
    )
    expect(dialog.locator("[data-connections], [data-connect-block]")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    rg.on_link(page, "dblclick", 0.3)
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    rg.on_link(page, "click")
    expect(page.locator(".rg-link-x")).to_have_count(1)  # selected: its cross sits past the middle
    rg.on_link(page, "dblclick")
    expect(page.locator("#rg-dialog form[data-kind=link]")).to_be_visible()
    assert len(rg.graph(page)["links"]) == 1
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    # Stage delete: Delete removes a focused link (the nodes stay), then a focused node with its links.
    rg.two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    link_id = rg.graph(page)["links"][0]["id"]
    page.locator(f"#rg-link-{link_id}").focus()
    page.keyboard.press("Delete")
    rg.link_to_count(page, 0)
    assert {n["id"] for n in rg.graph(page)["nodes"]} == {"final", "a", "b"}
    rg.settled(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 2")
    graph = rg.graph(page)
    assert {n["id"] for n in graph["nodes"]} == {"final", "b"}
    assert graph["links"] == []
    expect(page.locator("#rg-node-a")).to_have_count(0)
    expect(page.locator(".rg-link")).to_have_count(0)

    # Stage shift-click: adds to the selection, Delete removes both, Undo puts both back.
    head_a, head_b = rg.two_nodes(page)
    head_a.click()
    head_b.click(modifiers=["Shift"])
    expect(page.locator(".rg-node.is-selected")).to_have_count(2)
    expect(page.locator("#rg-hint")).to_have_text("Selected 2 items.")
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 1")
    assert [n["id"] for n in rg.graph(page)["nodes"]] == ["final"]
    undo.last.click()
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 3")

    # Stage undo after delete: puts back only what was removed, edits made since stay.
    head_a, _ = rg.two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    head_a.click()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 2")
    page.evaluate(
        "RuleGraph.update((g) => { g.nodes.find((n) => n.id === 'b').label = 'Renamed after'; })"
    )
    undo.last.click()
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 3")
    graph = rg.graph(page)
    assert {n["id"]: n["label"] for n in graph["nodes"]}["b"] == "Renamed after"
    assert [(link["from"]["node"], link["to"]["node"]) for link in graph["links"]] == [("a", "b")]

    # Stage final score: Delete never removes it, alone or among others.
    head_a, _ = rg.two_nodes(page)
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

    # Stage cancelled press: a pointer press that was cancelled does not block keyboard selection.
    rg.two_nodes(page)
    page.evaluate(
        """() => document.getElementById("rg-node-a")
            .dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}))"""
    )
    page.evaluate("""() => document.dispatchEvent(new PointerEvent("pointercancel"))""")
    page.locator("#rg-node-b").focus()
    expect(page.locator("#rg-node-b")).to_have_attribute("aria-current", "true")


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


def test_wiring_refusals_and_how_ports_are_drawn(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)

    # Stage wire: dragging from an output to an input wires two nodes; a second drop is refused.
    rg.two_nodes(page)
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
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

    # Stage refusal: a refused wire says why and adds no link.
    rg.bare_canvas(page, [("a", "tick", 20, 40), ("c", "add", 330, 40)])
    # A yes / no cannot go into the number input of an Add.
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "c", "terms"))
    expect(page.locator("#rg-hint")).to_contain_text("cannot go into a number input")
    assert rg.graph(page)["links"] == []

    # Stage port shapes: dot (one) or slot (several), empty / linked, and the stem says whether it has room.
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

    # Stage bands: one band per kind, hollow while open and solid once linked. Which kinds a port can take
    # is pinned in rescue/tests/test_rules_graph_check.py; here the bands follow the server's answer.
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
    rg.link_to_count(page, 2)
    # A slot holding links of two kinds has a part for each, solid.
    assert _bands(page, "p", "terms") == [
        (c, "solid") for c in _colors(page, ["number", "number_rows"])
    ]
    assert _bands(page, "l", "q") == [(c, "solid") for c in _colors(page, ["number_rows"])]

    # Stage redraw: after a link the node's open ports show the kinds it now sends (the server's new answer).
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

    # Stage ring: dragging a wire rings only the ports that can take its kind and keeps their parts.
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
    # nor into a Sum, which takes numbers per row only (same type, other kind)
    assert "s.in" not in ringed
    assert _bands(page, "p", "terms")  # the parts stay drawn under the ring
    assert (
        page.evaluate(
            "getComputedStyle(document.querySelector('#rg-node-p .rg-port[data-port=terms] .rg-dot svg')).visibility"
        )
        == "visible"
    )
    page.mouse.up()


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


def test_node_pop_ups_edit_values_show_problems_and_fit_the_window(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)
    dialog = page.locator("#rg-dialog")
    problems = page.get_by_role("list", name="Problems")

    # Stage edit: the pop-up edits its values and shows a problem under its field.
    rg.loose_number(page)
    page.locator("#rg-node-c1").focus()
    page.keyboard.press("Enter")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text("Number")
    expect(dialog.locator(NOTE)).to_contain_text("needs a number")
    field = dialog.get_by_label("Number", exact=True)
    expect(field).to_be_focused()
    field.fill("100")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "c1")["value"] == "100"
    expect(problems.get_by_text("needs a number")).to_have_count(0)

    # Stage apply errors: they never pile up or outlive the fix.
    rg.loose_number(page)
    dialog = rg.open_pop_up(page, "c1")
    expect(dialog.locator(NOTE)).to_have_count(1)  # the server-drawn note
    field = dialog.get_by_label("Number", exact=True)
    field.fill("1.1234567")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator(NOTE)).to_have_count(1)
    expect(dialog.locator(NOTE)).to_contain_text("more than 6 decimals")
    field.fill("1.12345678")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator(NOTE)).to_have_count(1)
    assert field.get_attribute("aria-invalid") == "true"
    field.fill("1.4")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "c1")["value"] == "1.4"

    # Stage problem entry: a problem list entry opens the node it names, on the field.
    rg.loose_number(page)
    entry = problems.get_by_role("button", name=re.compile("needs a number"))
    entry.focus()
    page.keyboard.press("Enter")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text("Number")
    expect(dialog.get_by_label("Number", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    # Stage Escape: closes the pop-up and returns the focus to the node.
    rg.loose_number(page)
    page.locator("#rg-node-c1").focus()
    page.keyboard.press("Enter")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-node-c1")).to_be_focused()

    # Stage node face: the main setting shows on the node without changing its size.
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

    # Stage whole values (last: it changes the window): every field shows its whole value, desktop and phone.
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 844})
        _long_values_canvas(page)
        for node_id in ("c1", "l1", "t1", "k1"):
            dialog = rg.open_pop_up(page, node_id)
            assert page.evaluate(_CLIPPED) == [], f"{node_id} at {width}"
            if node_id == "c1":
                assert dialog.get_by_label("Number", exact=True).input_value() == "-123456.123456"
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()


def test_keyboard_connect_and_where_the_focus_goes(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)
    dialog = page.locator("#rg-dialog")
    button = page.locator("[data-rg-connect-selected]")

    # Stage connect: a focused node is wired with the keyboard alone.
    rg.two_nodes(page)
    expect(button).to_be_disabled()
    page.locator("#rg-node-a").focus()  # Tab lands here and selects it
    expect(button).to_be_enabled()
    page.keyboard.press("c")  # C on the focused node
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
    rg.link_to_count(page, 1)
    (link,) = rg.graph(page)["links"]
    assert link["from"] == {"node": "a", "port": "value"}
    assert link["to"] == {"node": "b", "port": "in"}
    assert link["type"] == "number"
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    # Stage Shift+Tab: from a node to Connect wires that node, not the first one.
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("c", "add", 330, 140)])
    page.locator("#rg-node-c").focus()  # Tab lands on a node and selects it
    for _ in range(40):
        page.keyboard.press("Shift+Tab")
        if page.evaluate("document.activeElement.hasAttribute('data-rg-connect-selected')"):
            break
    expect(button).to_be_focused()
    expect(button).to_have_attribute("aria-label", "Connect \u201cAdd\u201d")
    expect(page.locator("#rg-node-c")).to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-node-a")).not_to_have_attribute("aria-current", "true")
    page.keyboard.press("Enter")
    expect(dialog.locator("#rg-popup-title")).to_have_text("Connect \u201cAdd\u201d")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    # Stage after a connect: the focus returns to the pick list just used.
    for type_, direction, used, target, next_port in (
        # "b" is gone: on to the next list, not back to "a"
        ("compare", "from", "b", "a/value", "result"),
        # "out" stays and is not the first list: focus stays
        ("add", "to", "out", "final/score", "out"),
    ):
        rg.bare_canvas(
            page, [("a", "number", 20, 40), ("n", "not", 20, 140), ("c", type_, 330, 40)]
        )
        page.locator("#rg-node-c").focus()
        page.keyboard.press("c")
        block = dialog.locator(
            f'[data-connect-block][data-direction="{direction}"][data-port="{used}"]'
        )
        block.locator("[data-pl-pop-btn]").click()
        block.locator(f'input[type=radio][value="{target}"]').check()
        block.get_by_role("button", name="Connect", exact=True).click()
        rg.link_to_count(page, 1)
        again = dialog.locator(f'[data-connect-block][data-port="{next_port}"]')
        expect(again.locator("button").first).to_be_focused()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()

    # Stage Shift+Tab out of the canvas: gives back the selection it started with. Slow: the keyboard walks
    # out of the canvas one Shift+Tab at a time, past every node and link in front of the one it started on,
    # so the selection really changes on the way.
    def tab_out_of_the_canvas():
        for _ in range(60):
            page.keyboard.press("Shift+Tab")
            if page.evaluate("!document.activeElement.closest('[data-rg-canvas]')"):
                return
        raise AssertionError("focus never left the canvas")

    def one_node():
        page.locator("#rg-node-c").focus()  # focus selects it
        return {"c"}, "Add"

    def two_selected():
        page.locator("#rg-node-a .rg-node-head").click()
        page.locator("#rg-node-b .rg-node-head").click(modifiers=["Shift"])
        # Focus is on b. The walk out passes a (already selected, so kept) and the Final score (which
        # replaces the selection).
        return {"a", "b"}, "Round"

    def a_link():
        rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
        rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "c", "terms"))
        rg.link_to_count(page, 2)
        second = rg.graph(page)["links"][1]["id"]
        page.locator(f"#rg-link-{second}").focus()  # the walk out passes the first link
        return {second}, None

    for select in (one_node, two_selected, a_link):
        rg.bare_canvas(
            page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("c", "add", 330, 140)]
        )
        ids, name = select()
        tab_out_of_the_canvas()
        assert {i["id"] for i in page.evaluate("RuleGraph.state.selected")} == ids, select.__name__
        if name:  # a node is selected: Connect names the last one
            expect(button).to_have_attribute("aria-label", f"Connect \u201c{name}\u201d")
        else:
            expect(button).to_be_disabled()


def _hold_apply(page) -> list:
    """Hold every Apply request until the test lets it go; returns the held routes."""
    held = []
    page.route(
        "**/rules/**",
        lambda route: (
            held.append(route)
            if "action=apply" in (route.request.post_data or "")
            else route.continue_()
        ),
    )
    return held


def _wait_held(page, held):
    """Wait until an Apply request is held (the route handler runs while Playwright talks to the page)."""
    for _ in range(5000):
        if held:
            return
        page.evaluate("0")
    raise AssertionError("the apply request was never sent")


def test_late_answers_never_undo_what_the_user_did_since(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)
    dialog = page.locator("#rg-dialog")

    # Stage late close event: a pop-up opened in the same task as a close is not emptied by the late close event.
    rg.two_nodes(page)
    rg.open_pop_up(page, "a")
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
    rg.frames(page, 3)  # past the late close event
    expect(dialog.locator('form[data-node="b"]')).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-node-b")).to_be_focused()

    # Stage late apply, other pop-up: the answer updates the draft but leaves a newer pop-up open.
    rg.two_nodes(page)
    held = _hold_apply(page)
    dialog = rg.open_pop_up(page, "a")
    dialog.get_by_label("Number", exact=True).fill("7")
    dialog.get_by_role("button", name="Apply").click()
    _wait_held(page, held)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    rg.open_pop_up(page, "b")
    held[0].continue_()
    page.unroute("**/rules/**")
    page.wait_for_function(
        "RuleGraph.state.graph.nodes.find((n) => n.id === 'a').settings.value === '7'"
    )
    rg.frames(page)
    expect(dialog.locator('form[data-node="b"]')).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()

    # Stage late apply, same pop-up: the answer for a node opened again is dropped.
    rg.bare_canvas(page, [("a", "number", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.find((n) => n.id === "a").settings = {value: "3"};
        })"""
    )
    held = _hold_apply(page)
    dialog = rg.open_pop_up(page, "a")
    dialog.get_by_label("Number", exact=True).fill("7")
    dialog.get_by_role("button", name="Apply").click()
    _wait_held(page, held)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    dialog = rg.open_pop_up(page, "a")
    held[0].continue_()
    page.unroute("**/rules/**")  # the second Apply goes through
    rg.settled(page)  # the held answer is back and its handler has run
    rg.frames(page)
    assert rg.settings(page, "a")["value"] == "3"  # the stale answer was not applied
    field = dialog.get_by_label("Number", exact=True)
    expect(field).to_have_value("3")
    field.fill("5")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert rg.settings(page, "a")["value"] == "5"
