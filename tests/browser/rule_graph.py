"""Helpers for the rule graph editor's browser tests (test_rescue_rule_graph*.py)."""

import json

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.rules.service import rule_set_for
from rescue.tests.graph_builder import GraphBuilder
from rescue.tests.views_helpers import _run_stage


def wide_rules() -> dict:
    """A valid graph far wider than the canvas: a chain of Add nodes laid out left to right."""
    b = GraphBuilder("line", "Wide")
    b.add("c0", "number", value="1")
    previous = "c0.value"
    for i in range(1, 30):
        b.add(f"s{i}", "add")
        b.link(previous, f"s{i}.terms")
        previous = f"s{i}.out"
    b.add("whole", "round")
    b.link(previous, "whole.in")
    b.link("whole.out", "final.score")
    return b.layout().graph


# The editor checks the draft with the server 200 ms after each edit and redraws the nodes (ports and
# heads included) when the answer is back: a box read between finding an element and measuring it, or
# a press on it, meets the old element gone. This counts the edits not yet sent for checking and the
# requests not yet answered, for `settled`. The answer's handler runs right after the counter drops.
TRACK_CHECKS = """() => {
    const post = RuleGraph.post;
    let unsent = false;
    let open = 0;
    RuleGraph.on("change", () => { unsent = true; });
    RuleGraph.post = (action, values) => {
        if (action === "check") unsent = false;
        open += 1;
        const sent = post(action, values);
        sent.then(() => { open -= 1; }, () => { open -= 1; });
        return sent;
    };
    window.rgSettled = () => !unsent && open === 0;
}"""


def open_editor(page, smoke):
    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RSC")
    stage = _run_stage(league=league)
    rule_set = rule_set_for(stage)
    rule_set.definition = wide_rules()
    rule_set.save()
    url = reverse(
        "rescue:rule_set_edit",
        kwargs={
            "slug": smoke.tournament.slug,
            "abbrev": "RSC",
            "pk": stage.pk,
            "rule_set": rule_set.pk,
        },
    )
    page.goto(url)
    page.wait_for_function("window.RuleGraph")
    page.evaluate(TRACK_CHECKS)
    return rule_set


def settled(page):
    """Wait until the editor has answered every edit so far: the server's check is back and the graph redrawn."""
    page.wait_for_function("window.rgSettled()")


def graph(page) -> dict:
    return json.loads(page.locator("#rg-graph").input_value())


def stripped(draft: dict) -> dict:
    """The graph without node positions: what moving a node must leave alone."""
    draft = json.loads(json.dumps(draft))
    for node in draft["nodes"]:
        node.pop("pos", None)
    return draft


def open_group(page, label: str):
    """Open the palette menu that holds the node type called ``label``; returns the menu."""
    group = page.evaluate(
        "(l) => Object.values(RuleGraph.palette.types).find((t) => t.label === l).group", label
    )
    button = page.locator("[data-rg-palette]").get_by_role("button", name=group, exact=True)
    if button.get_attribute("aria-expanded") != "true":
        button.click()
    menu = page.locator("#" + button.get_attribute("aria-controls"))
    menu.wait_for(state="visible")
    return menu


def palette_row(page, label: str):
    """The palette button of a node type, its menu opened first (a one-type group is a plain button)."""
    plain = page.locator("[data-rg-palette] > button.rg-chip-single").filter(has_text=label)
    if plain.count():
        return plain.first
    return open_group(page, label).get_by_role("button", name=label, exact=True)


def add_from_palette(page, label: str) -> str:
    """Add a node of the type called ``label`` through its palette menu; returns the new node's id."""
    palette_row(page, label).click()
    return graph(page)["nodes"][-1]["id"]


def node(node_id: str):
    """A node's element; ids may hold a dot, which a #id selector cannot."""
    return f'[id="rg-node-{node_id}"]'


def bare_canvas(page, nodes: list[tuple[str, str, int, int]]):
    """Clear the draft down to the Final node (below the first nodes) plus the given (id, type, x, y) nodes,
    wait for them to be described and show the graph's corner at 100%."""
    page.evaluate(
        """(nodes) => {
            RuleGraph.update((g) => {
              const final = g.nodes.find((n) => n.type === "final");
              final.pos = {x: 330, y: 220};
              g.nodes = [final];
              g.links = [];
            });
            nodes.forEach(([id, type, x, y]) => RuleGraph.update((g) => {
              const spec = RuleGraph.palette.types[type];
              g.nodes.push({id, type, label: spec.label, settings: structuredClone(spec.defaults),
                            pos: {x, y}});
            }));
        }""",
        nodes,
    )
    for node_id, *_ in nodes:
        page.wait_for_function(f"{node_id!r} in RuleGraph.state.ports")
    settled(page)
    page.evaluate("RuleGraph.view.set(0, 0, 1)")


def view(page) -> dict:
    """The canvas view: {x, y, k}, the graph's corner in px and the zoom."""
    return page.evaluate("RuleGraph.view.get()")


def show(page, node_id: str, zoom: float = 1.0):
    """Zoom to ``zoom`` with the node in the middle of the canvas."""
    page.evaluate(
        """([id, k]) => {
            const el = document.getElementById("rg-node-" + id);
            const c = document.getElementById("rg-canvas");
            RuleGraph.view.set(c.clientWidth / 2 - (el.offsetLeft + el.offsetWidth / 2) * k,
                               c.clientHeight / 2 - (el.offsetTop + el.offsetHeight / 2) * k, k);
        }""",
        [node_id, zoom],
    )


def centre(locator) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def canvas_centre(page) -> tuple[float, float]:
    return centre(page.locator("#rg-canvas"))


def port(page, node_id: str, port_id: str):
    return page.locator(f'#rg-node-{node_id} .rg-port[data-port="{port_id}"] .rg-dot')


def drag(page, source, target):
    """Drag from one port to another; returns once the editor has finished with the drop (a wire made, or
    refused), so the next read of a node finds the redrawn one."""
    source.scroll_into_view_if_needed()
    a, b = source.bounding_box(), target.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move((a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2, steps=4)
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=4)
    page.mouse.up()
    settled(page)


def settings(page, node_id: str) -> dict:
    return next(n for n in graph(page)["nodes"] if n["id"] == node_id)["settings"]


def open_pop_up(page, node_id: str):
    page.locator(node(node_id)).focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog.locator("form")).to_be_visible()
    return dialog


def connect(page, node_id: str, port_id: str, target: str):
    """Wire ``node_id``'s output ``port_id`` to ``target`` ("node/port") with the "Connect to..." pop-up."""
    dialog = open_pop_up(page, node_id)
    block = dialog.locator(f'[data-connect-block][data-direction="to"][data-port="{port_id}"]')
    wired = dialog.locator("[data-wire]").count()
    block.locator("[data-pl-pop-btn]").click()
    block.locator(f'input[type=radio][value="{target}"]').check()
    block.get_by_role("button", name="Connect", exact=True).click()
    expect(dialog.locator("[data-wire]")).to_have_count(wired + 1)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
