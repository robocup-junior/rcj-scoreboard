"""Browser checks for the rule graph editor."""

import json
import re

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.rules.service import rule_set_for
from rescue.tests.views_helpers import _run_stage


def _open_editor(page, smoke):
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


def test_the_problem_list_follows_the_draft(host_page, smoke):
    page = host_page
    rule_set = _open_editor(page, smoke)
    problems = page.get_by_role("list", name="Problems")
    expect(page.locator("#rg-problem-count")).to_have_text("No problems")
    # Cut every wire: the Final score has nothing feeding it.
    page.evaluate("RuleGraph.update((g) => { g.links = []; })")
    expect(problems.get_by_role("button", name="Final score", exact=False).first).to_be_visible()
    expect(page.locator("#rg-problem-count")).not_to_have_text("No problems")
    # An input nobody linked to a judge field is a note, listed after the errors.
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.push({id: RuleGraph.newId("n"), type: "tick", label: "Loose tick",
                          settings: {}, pos: {x: 10, y: 10}});
        })"""
    )
    note = problems.locator("li[data-level=note]", has_text="is not linked to")
    expect(note).to_have_count(1)
    expect(note).to_contain_text("Loose tick")
    levels = page.eval_on_selector_all("#rg-problems li", "els => els.map(e => e.dataset.level)")
    assert levels == sorted(levels, key=lambda level: level != "error")
    assert page.locator("#rg-graph").input_value() != ""
    rule_set.refresh_from_db()
    assert not any(n["label"] == "Loose tick" for n in rule_set.definition["nodes"])


def _graph(page) -> dict:
    return json.loads(page.locator("#rg-graph").input_value())


def _stripped(graph: dict) -> dict:
    """The graph without node positions: what moving a node must leave alone."""
    graph = json.loads(json.dumps(graph))
    for node in graph["nodes"]:
        node.pop("pos", None)
    return graph


def _bare_canvas(page, nodes: list[tuple[str, str, int, int]]):
    """Clear the draft down to the Final node plus the given (id, type, x, y) nodes, and wait for their ports."""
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
        page.wait_for_function(f"(RuleGraph.state.ports[{node_id!r}] || []).length > 0")


def _port(page, node_id: str, port_id: str):
    return page.locator(f'#rg-node-{node_id} .rg-port[data-port="{port_id}"] .rg-dot')


def _drag(page, source, target):
    source.scroll_into_view_if_needed()
    a, b = source.bounding_box(), target.bounding_box()
    page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    page.mouse.down()
    page.mouse.move((a["x"] + b["x"]) / 2, (a["y"] + b["y"]) / 2, steps=4)
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=4)
    page.mouse.up()


def test_a_node_is_added_from_the_palette_with_the_keyboard(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    before = len(_graph(page)["nodes"])
    expect(page.locator("#rg-problem-count")).to_have_text("No problems")
    chip = page.get_by_role("button", name="Rounding", exact=True)
    chip.focus()
    page.keyboard.press("Enter")
    graph = _graph(page)
    assert len(graph["nodes"]) == before + 1
    added = graph["nodes"][-1]
    assert added["type"] == "rounding"
    assert "pos" in added
    node = page.locator(f"#rg-node-{added['id']}")
    expect(node).to_be_focused()
    expect(node).to_have_attribute("role", "group")
    expect(node).to_have_attribute("aria-label", re.compile(r"^Rounding, .*problem"))
    assert page.evaluate("RuleGraph.state.selection.id") == added["id"]
    # An unwired Rounding feeds nothing and misses its input: the list changes.
    expect(page.locator("#rg-problem-count")).not_to_have_text("No problems")
    expect(
        page.get_by_role("list", name="Problems")
        .get_by_role("button", name="Rounding", exact=False)
        .first
    ).to_be_visible()


def test_dragging_from_an_output_to_an_input_wires_two_nodes(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _bare_canvas(page, [("a", "fixed", 20, 40), ("b", "rounding", 330, 40)])
    _drag(page, _port(page, "a", "points"), _port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    (link,) = _graph(page)["links"]
    assert link["from"] == {"node": "a", "port": "points"}
    assert link["to"] == {"node": "b", "port": "in"}
    assert link["type"] == "points"
    expect(page.locator(f"#rg-link-{link['id']}")).to_have_attribute(
        "aria-label", "Link from Fixed points to Rounding"
    )
    expect(page.locator(f"#rg-link-{link['id']}")).to_have_attribute("role", "button")
    # Dropping on the same node's input again is refused by the server: no second link.
    _drag(page, _port(page, "a", "points"), _port(page, "b", "in"))
    expect(page.locator("#rg-hint")).to_contain_text("Already wired")
    assert len(_graph(page)["links"]) == 1


def test_a_refused_wire_says_why_and_adds_no_link(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _bare_canvas(page, [("a", "fixed", 20, 40), ("c", "pointsPer", 330, 40)])
    # Points cannot go into the count input of "Points per".
    _drag(page, _port(page, "a", "points"), _port(page, "c", "count"))
    expect(page.locator("#rg-hint")).to_contain_text("cannot go into a count input")
    assert _graph(page)["links"] == []


def test_moving_a_node_only_changes_its_position(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    before = _graph(page)
    head = page.locator("#rg-node-final .rg-node-head")
    head.scroll_into_view_if_needed()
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
    after = _graph(page)
    assert after != before
    assert _stripped(after) == _stripped(before)
    # The server sees nothing to save, and no node is marked changed.
    expect(page.locator("[data-rg-changes]")).to_be_hidden()
    assert page.locator(".rg-node.rg-changed").count() == 0
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Nothing to save: there are no changes.")).to_be_visible()


def test_delete_removes_a_selected_node_and_its_links(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _bare_canvas(page, [("a", "fixed", 20, 40), ("b", "rounding", 330, 40)])
    _drag(page, _port(page, "a", "points"), _port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    link_id = _graph(page)["links"][0]["id"]
    # A link of its own: focus it and delete it, the nodes stay.
    page.locator(f"#rg-link-{link_id}").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.links.length === 0")
    assert {n["id"] for n in _graph(page)["nodes"]} == {"final", "a", "b"}
    _drag(page, _port(page, "a", "points"), _port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Delete")
    page.wait_for_function("RuleGraph.state.graph.nodes.length === 2")
    graph = _graph(page)
    assert {n["id"] for n in graph["nodes"]} == {"final", "b"}
    assert graph["links"] == []
    expect(page.locator("#rg-node-a")).to_have_count(0)
    expect(page.locator(".rg-link")).to_have_count(0)


def _loose_ceiling(page):
    """A Ceiling with no number, on a bare canvas, once the server has described its ports."""
    _bare_canvas(page, [("c1", "ceiling", 20, 40)])
    page.evaluate(
        """() => RuleGraph.update((g) => {
            const node = g.nodes.find((n) => n.id === "c1");
            node.label = "Cap";
            node.settings = {};
        })"""
    )
    expect(page.get_by_role("list", name="Problems").get_by_text("needs a number")).to_be_visible()


def _node_settings(page, node_id: str) -> dict:
    return next(n for n in _graph(page)["nodes"] if n["id"] == node_id)["settings"]


def test_a_node_pop_up_edits_its_values_and_shows_a_problem_under_its_field(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _loose_ceiling(page)
    page.locator("#rg-node-c1").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text("Ceiling (highest)")
    expect(dialog.locator('[data-field="value"] [data-field-error]')).to_contain_text(
        "needs a number"
    )
    field = dialog.get_by_label("Highest")
    expect(field).to_be_focused()
    field.fill("100")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert _node_settings(page, "c1")["value"] == 100
    expect(page.get_by_role("list", name="Problems").get_by_text("needs a number")).to_have_count(0)


def test_four_decimals_are_refused_inside_the_pop_up(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _bare_canvas(page, [("f1", "factorConst", 20, 40)])
    before = _node_settings(page, "f1")
    page.locator("#rg-node-f1").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_label("Factor (like 1.1)").fill("1.2345")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog.locator('[data-field="factorMilli"] [data-field-error]')).to_contain_text(
        "more than 3 decimals"
    )
    expect(dialog).to_be_visible()
    assert _node_settings(page, "f1") == before
    dialog.get_by_label("Factor (like 1.1)").fill("1.235")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    assert _node_settings(page, "f1")["factorMilli"] == 1235


def test_connect_to_wires_two_nodes_without_a_mouse(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _bare_canvas(page, [("a", "fixed", 20, 40), ("b", "rounding", 330, 40)])
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    block = dialog.locator('[data-connect-block][data-direction="to"][data-port="points"]')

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
    (link,) = _graph(page)["links"]
    assert link["from"] == {"node": "a", "port": "points"}
    assert link["to"] == {"node": "b", "port": "in"}
    assert link["type"] == "points"
    expect(dialog.locator(f'[data-wire="{link["id"]}"]')).to_be_visible()
    # The wire can be taken back from the same pop-up, with the keyboard.
    dialog.locator("[data-rg-unlink]").focus()
    page.keyboard.press("Enter")
    page.wait_for_function("RuleGraph.state.graph.links.length === 0")


def test_a_problem_list_entry_opens_the_node_it_names(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _loose_ceiling(page)
    entry = page.get_by_role("list", name="Problems").get_by_role(
        "button", name=re.compile("needs a number")
    )
    entry.focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#rg-popup-title")).to_have_text("Ceiling (highest)")
    expect(dialog.get_by_label("Highest")).to_be_focused()


def test_escape_closes_the_pop_up_and_returns_focus_to_the_node(host_page, smoke):
    page = host_page
    _open_editor(page, smoke)
    _loose_ceiling(page)
    page.locator("#rg-node-c1").focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#rg-node-c1")).to_be_focused()
