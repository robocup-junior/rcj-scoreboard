"""Helpers for the rule graph editor's browser tests (test_rescue_rule_graph*.py)."""

import json

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.rules.service import rule_set_for
from rescue.tests.views_helpers import _run_stage


def open_editor(page, smoke):
    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RSC")
    stage = _run_stage(league=league)
    rule_set = rule_set_for(stage)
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
    return rule_set


def graph(page) -> dict:
    return json.loads(page.locator("#rg-graph").input_value())


def stripped(draft: dict) -> dict:
    """The graph without node positions: what moving a node must leave alone."""
    draft = json.loads(json.dumps(draft))
    for node in draft["nodes"]:
        node.pop("pos", None)
    return draft


def node(node_id: str):
    """A node's element; bundled ids may hold a dot, which a #id selector cannot."""
    return f'[id="rg-node-{node_id}"]'


def bare_canvas(page, nodes: list[tuple[str, str, int, int]]):
    """Clear the draft down to the Final node plus the given (id, type, x, y) nodes, and wait for them to be described."""
    page.evaluate(
        """(nodes) => {
            RuleGraph.update((g) => {
              const final = g.nodes.find((n) => n.type === "final");
              final.pos = {x: 640, y: 40};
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


def port(page, node_id: str, port_id: str):
    return page.locator(f'#rg-node-{node_id} .rg-port[data-port="{port_id}"] .rg-dot')


def drag(page, source, target):
    source.scroll_into_view_if_needed()
    a, b = source.bounding_box(), target.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move((a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2, steps=4)
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=4)
    page.mouse.up()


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
    # The pop-up hands focus back to the node in its close event, a moment after it hides: wait for
    # that, or the next focus() is undone and Enter opens this node again.
    expect(page.locator(node(node_id))).to_be_focused()
