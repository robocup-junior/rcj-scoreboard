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


def palette_row(page, label: str):
    """The palette button of a node type: every kind is always on show."""
    return page.locator("[data-rg-palette]").get_by_role("button", name=label, exact=True)


def add_from_palette(page, label: str) -> str:
    """Add a node of the type called ``label`` from the palette; returns the new node's id."""
    palette_row(page, label).click()
    return graph(page)["nodes"][-1]["id"]


def node(node_id: str):
    """A node's element; ids may hold a dot, which a #id selector cannot."""
    return f'[id="rg-node-{node_id}"]'


def bare_canvas(page, nodes: list[tuple[str, str, int, int]]):
    """Clear the draft down to the Final node (below the first nodes) plus the given (id, type, x, y) nodes,
    wait for them to be described and show the graph's corner at 100%. It also forgets the undo steps and
    the selection of whatever came before, so one test can run many stages on one page."""
    page.locator("#rg-canvas").scroll_into_view_if_needed()
    page.evaluate(
        """(nodes) => {
            for (let i = 0; i < 51; i += 1) RuleGraph.history.undo();
            RuleGraph.select(null);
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


# A canvas as roomy as a desktop's, so everything fits without scrolling the page.
VIEWPORT = {"width": 1600, "height": 1000}


def open_wide(page, smoke):
    """``open_editor`` in a desktop-sized window, with the canvas in view."""
    page.set_viewport_size(VIEWPORT)
    rule_set = open_editor(page, smoke)
    page.locator("#rg-canvas").scroll_into_view_if_needed()
    return rule_set


def frames(page, count: int = 2):
    """Wait ``count`` animation frames: every ResizeObserver callback and queued event for the layout so far
    has run."""
    page.evaluate(
        """(count) => new Promise((done) => {
            const tick = () => (count-- <= 0 ? done() : requestAnimationFrame(tick));
            tick();
        })""",
        count,
    )


def canvas_box(page) -> dict:
    return page.locator("#rg-canvas").bounding_box()


def zoom(page) -> float:
    return view(page)["k"]


def positions(page) -> dict:
    return {n["id"]: (n["pos"]["x"], n["pos"]["y"]) for n in graph(page)["nodes"]}


def selected_ids(page) -> list[str]:
    return page.evaluate("RuleGraph.state.selected.map((s) => s.id)")


def near(a: float, b: float, tolerance: float = 1.5):
    assert abs(a - b) <= tolerance, f"{a} is not within {tolerance} of {b}"


def wheel(page, x, y, delta):
    page.mouse.move(x, y)
    page.mouse.wheel(0, delta)


def link_to_count(page, count: int):
    page.wait_for_function(f"RuleGraph.state.graph.links.length === {count}")


def on_link(page, action: str, along: float = 0.5):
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


def two_nodes(page):
    """Number a and Round b side by side; returns their heads."""
    bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    return page.locator("#rg-node-a .rg-node-head"), page.locator("#rg-node-b .rg-node-head")


def three_nodes(page):
    """Number a and Round b side by side, Number c below, the Final score right of c; view at 100%."""
    bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("c", "number", 20, 330)])
    return [page.locator(f"#rg-node-{i} .rg-node-head") for i in "abc"]


def far_canvas(page):
    """Two nodes and one far away (out of view at 100%)."""
    bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("far", "number", 1700, 1100)]
    )
    return page.locator("#rg-node-a .rg-node-head")


def loose_number(page):
    """A Number with no value, on a bare canvas, once the server has described its ports."""
    bare_canvas(page, [("c1", "number", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            const node = g.nodes.find((n) => n.id === "c1");
            node.label = "Cap";
            node.settings = {};
        })"""
    )
    expect(page.get_by_role("list", name="Problems").get_by_text("needs a number")).to_be_visible()
