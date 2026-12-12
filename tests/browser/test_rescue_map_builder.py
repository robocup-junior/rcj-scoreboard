"""The map builders in a real browser: what only JavaScript, focus and layout show.

The rules of placing are ``rescue/tests/test_map_elements.py``'s (Line) and
``rescue/tests/test_maze_placement.py``'s (Maze); the browser's twins answer the same cases here.
Which types the palette holds is the stage's rule set, checked in ``test_map_builder_maze.py``.
"""

import json
import re
from pathlib import Path

from playwright.sync_api import expect

from rescue.maps import format as map_format
from rescue.models import RescueMap, RescueRun
from rescue.rules.layout.element_types import standard_types
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import new_node
from rescue.tests.maze_map_editor_helpers import _maze_stage
from rescue.tests.views_helpers import _map_editor_url, _run_stage

CASES = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/map_elements.json").read_text("utf-8")
)["cases"]

# Runs every fixture case with the browser's port and returns the names of the ones that answer
# differently from what the fixture (and so the server) says.
DIFFERENT_CASES = """
(cases) => {
  const P = window.RCJMapPlacement;
  const canon = (v) => JSON.stringify(v, (k, x) => (x && typeof x === 'object' && !Array.isArray(x)
    ? Object.fromEntries(Object.keys(x).sort().map((key) => [key, x[key]])) : x));
  return cases.filter((c) => {
    const definition = JSON.parse(JSON.stringify(c.definition));
    try {
      P[c.op](definition, c.kind, c.type, c.tile, c.edge);
    } catch (error) {
      return !(error instanceof P.PlacementError) || error.message !== c.expect.error;
    }
    return 'error' in c.expect || canon(P.placements(definition, c.kind, c.type)) !== canon(c.expect.placements);
  }).map((c) => c.name);
}
"""

LINE_MAP = {
    "width": 3,
    "length": 2,
    "height": 1,
    "tiles": {
        "0,0,0": {"tileType": {"_id": "straight", "image": "tile-0.png"}},
        "1,0,0": {"tileType": {"_id": "corner", "image": "tile-0.png"}},
    },
}


def open_editor(page, stage, map_):
    page.goto(_map_editor_url(stage.league.tournament, stage.league, stage, map_))


def line_editor(page, stage, **extra):
    map_ = RescueMapFactory(stage=stage, width=3, length=2, definition=LINE_MAP, **extra)
    open_editor(page, stage, map_)
    return map_


def cell(page, x, y):
    return page.locator(f'[data-x="{x}"][data-y="{y}"]')


def elements_mode(page):
    page.get_by_role("button", name="Elements", exact=True).click()


def chip(page, name):
    return page.locator("[data-elements-palette] button").filter(has_text=name)


def test_the_browsers_placing_answers_the_servers_on_every_fixture_case(host_page, live_server):
    page = host_page
    page.goto(live_server.url + "/")
    page.add_script_tag(url=f"{live_server.url}/static/js/rescue_map_placement.js")
    assert len(CASES) >= 15
    assert page.evaluate(DIFFERENT_CASES, CASES) == []


def test_arm_a_ramp_place_it_and_take_it_off_again_on_a_line_map(host_page, smoke):
    page = host_page
    line_editor(page, _run_stage(smoke.tournament))
    cards = page.locator("[data-elements-cards]")
    expect(page.locator("[data-elements-panel]")).to_be_hidden()
    elements_mode(page)
    expect(page.locator("[data-elements-panel]")).to_be_visible()

    chip(page, "Ramp").click()
    cell(page, 0, 0).click()
    expect(cell(page, 0, 0).locator(".map-editor-badge.ramp")).to_be_visible()
    expect(chip(page, "Ramp").locator(".count")).to_have_text("1")
    expect(cards.locator("li").filter(has_text="Ramp").locator("strong")).to_have_text("1")

    cell(page, 0, 0).click()  # the same tile again takes it off
    expect(page.locator(".map-editor-badge.ramp")).to_have_count(0)
    expect(chip(page, "Ramp").locator(".count")).to_have_text("0")

    cell(page, 2, 1).click()  # no tile there: refused in words, nothing changes
    expect(page.locator("[data-elements-status]")).to_have_text("Place a tile there first.")
    expect(page.locator(".map-editor-badge.ramp")).to_have_count(0)


def test_a_marker_the_rule_set_added_is_drawn_on_its_tile_and_saved_with_the_map(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    rule_set = rule_set_for(stage)
    rule_set.definition["nodes"].append(new_node("ticks", "in_tunnel", label="Tunnel"))
    rule_set.save()
    line_editor(page, stage)
    elements_mode(page)
    chip(page, "Tunnel").click()
    cell(page, 1, 0).click()
    expect(cell(page, 1, 0).locator(".map-el-mark")).to_have_text("TUN")
    page.get_by_role("button", name="Save map").click()
    expect(cell(page, 1, 0).locator(".map-el-mark")).to_have_text("TUN")


def test_the_keyboard_places_from_a_roving_tab_stop_and_keeps_the_focus(host_page, smoke):
    page = host_page
    line_editor(page, _run_stage(smoke.tournament))
    elements_mode(page)
    chip(page, "Ramp").click()
    expect(page.locator("[data-map-grid] [tabindex='0']")).to_have_count(1)
    cell(page, 0, 0).focus()
    page.keyboard.press("ArrowRight")
    expect(cell(page, 1, 0)).to_be_focused()
    page.keyboard.press("Enter")
    expect(cell(page, 1, 0).locator(".map-editor-badge.ramp")).to_be_visible()
    expect(cell(page, 1, 0)).to_be_focused()  # the grid was drawn again; the focus came back
    expect(cell(page, 1, 0)).to_have_attribute("aria-label", "Tile (1, 0): Ramp")
    page.keyboard.press("Delete")
    expect(page.locator(".map-editor-badge.ramp")).to_have_count(0)
    expect(cell(page, 1, 0)).to_be_focused()


def test_a_map_with_judged_runs_cannot_be_placed_on_and_offers_a_duplicate(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    map_ = line_editor(page, stage, name="Played")
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    page.reload()
    expect(page.get_by_role("alert").filter(has_text="judged runs")).to_be_visible()
    expect(page.get_by_role("button", name="Save map")).to_be_disabled()
    elements_mode(page)
    expect(chip(page, "Ramp")).to_be_disabled()
    page.get_by_role("button", name="Duplicate map").click()
    expect(page).to_have_url(re.compile(rf"/maps/(?!{map_.pk}/)\d+/edit/$"))


# --- the Maze builder -------------------------------------------------------------------------

PLACEMENT_CASES = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/maze_placement.json").read_text("utf-8")
)["cases"]
RING_FIXTURE = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/rings.json").read_text("utf-8")
)

# Runs every shared placement case with the browser's model; returns the names of the cases that
# answer differently from the fixture (and so from rescue/maps/maze_placement.py).
DIFFERENT_PLACEMENTS = """
({cases, types}) => {
  const M = window.RCJMapModel;
  const T = M.typeMap(types);
  const canon = (v) => JSON.stringify(v, (k, x) => (x && typeof x === 'object' && !Array.isArray(x)
    ? Object.fromEntries(Object.keys(x).sort().map((key) => [key, x[key]])) : x));
  const part = (v) => (Array.isArray(v) && v.length && v[0].id
    ? v.slice().sort((a, b) => (a.id < b.id ? -1 : 1)) : v);
  const ops = {
    place: (d, ...a) => M.place(d, T, ...a),
    remove: (d, ...a) => M.remove(d, T, ...a),
    set_start: (d, ...a) => M.setStart(d, T, ...a),
    set_stairs: (d, t, f) => M.setStairs(d, t, f),
    set_wall: (d, ...a) => M.setWall(d, ...a),
  };
  return cases.filter((c) => {
    const doc = JSON.parse(JSON.stringify(c.doc));
    try {
      ops[c.op](doc, ...c.args);
    } catch (error) {
      return !(error instanceof M.PlacementError) || error.message !== c.expect.error;
    }
    if ('error' in c.expect) return true;
    return Object.keys(c.expect.doc).some((k) => canon(part(doc[k])) !== canon(part(c.expect.doc[k])));
  }).map((c) => c.name);
}
"""

# Every ring pattern of the fixture through the browser's rule, and the generator for each state.
RING_RULE = """
({rule, patterns}) => {
  const R = window.RCJRings;
  const wrong = patterns.filter(([p, s]) => R.state([...p], rule) !== s).length;
  const drawn = R.stateNames(rule).map((s) => {
    for (let i = 0; i < 200; i += 1) {
      const p = R.pattern(s, rule, Math.random, null);
      if (R.state(p, rule) !== s) return s;
    }
    return null;
  }).filter(Boolean);
  return {wrong, drawn};
}
"""


def maze_doc(size=(5, 4, 1), start=(0, 0, 0), walls=(), elements=(), **extra):
    """A Maze map document: ``walls`` are (x, y, z, side), ``elements`` are (type, x, y, z, edge, attrs)."""
    return map_format.read(
        {
            "format": "rcj-rescue-map",
            "version": 1,
            "league": "maze",
            "name": "Builder maze",
            "size": {"width": size[0], "length": size[1], "floors": size[2]},
            "start": dict(zip("xyz", start, strict=True)) if start else None,
            "walls": [dict(zip(("x", "y", "z", "side"), w, strict=True)) for w in walls],
            "elements": [
                {
                    "id": f"{t}@{x},{y},{z}#{edge or 0}",
                    "type": t,
                    "tile": [x, y, z],
                    **({"edge": edge} if edge else {}),
                    "attrs": attrs,
                }
                for t, x, y, z, edge, attrs in elements
            ],
            **extra,
        }
    )


def open_maze(page, stage, document, **extra):
    map_ = RescueMapFactory(
        stage=stage,
        name="Builder maze",
        width=document["size"]["width"],
        length=document["size"]["length"],
        height=document["size"]["floors"],
        definition=document,
        **extra,
    )
    open_editor(page, stage, map_)
    expect(page.locator(".maze-tile").first).to_be_visible()
    return map_


def tile(page, x, y):
    return page.locator(f'.maze-tile[data-x="{x}"][data-y="{y}"]')


def edge(page, x, y, side):
    return page.locator(f'.maze-edge[data-x="{x}"][data-y="{y}"][data-side="{side}"]')


def centre(locator):
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(page, start, end, *, shift=False):
    """Press on ``start``, move along to ``end`` and let go, like a hand does."""
    if shift:
        page.keyboard.down("Shift")
    page.mouse.move(*centre(start))
    page.mouse.down()
    page.mouse.move(*centre(end), steps=10)
    page.mouse.up()
    if shift:
        page.keyboard.up("Shift")


def tool(page, name):
    page.locator(f'[data-tool="{name}"]').click()


def walls_of(page):
    return page.locator(".maze-edge.is-wall:not(.is-border)")


def saved_elements(map_):
    return RescueMap.objects.get(pk=map_.pk).definition["elements"]


def test_the_browsers_model_answers_the_servers_placing_cases(host_page, live_server):
    page = host_page
    page.goto(live_server.url + "/")
    for script in ("rescue_cognitive_rings", "rescue_map_model"):
        page.add_script_tag(url=f"{live_server.url}/static/js/{script}.js")
    assert len(PLACEMENT_CASES) >= 30
    types = list(standard_types("maze").values())
    assert page.evaluate(DIFFERENT_PLACEMENTS, {"cases": PLACEMENT_CASES, "types": types}) == []


def test_the_browsers_ring_rule_gives_every_pattern_its_state_and_the_generator_each_state(
    host_page, live_server
):
    page = host_page
    page.goto(live_server.url + "/")
    page.add_script_tag(url=f"{live_server.url}/static/js/rescue_cognitive_rings.js")
    assert len(RING_FIXTURE["patterns"]) == 5**5
    assert page.evaluate(RING_RULE, RING_FIXTURE) == {"wrong": 0, "drawn": []}


def test_a_wall_is_drawn_and_erased_by_dragging_and_the_outer_wall_stays(host_page, smoke):
    page = host_page
    open_maze(page, _maze_stage(smoke.tournament), maze_doc())
    expect(walls_of(page)).to_have_count(0)
    drag(
        page, edge(page, 2, 0, "west"), edge(page, 2, 2, "west")
    )  # down the line between columns 2 and 3
    expect(walls_of(page)).to_have_count(3)
    for y in range(3):
        expect(edge(page, 2, y, "west")).to_have_class(re.compile("is-wall"))
    drag(page, edge(page, 2, 1, "west"), edge(page, 2, 2, "west"), shift=True)
    expect(walls_of(page)).to_have_count(1)
    edge(page, 2, 0, "west").click()  # a click on a wall takes it away
    expect(walls_of(page)).to_have_count(0)
    border = edge(page, 0, 0, "north")
    expect(border).to_have_class(re.compile("is-border"))
    page.mouse.move(*centre(border))
    page.mouse.down()
    page.mouse.up()
    expect(border).to_have_class(re.compile("is-wall"))
    expect(page.locator("[data-builder-status]")).to_have_text("The outer wall can't be changed.")


def test_a_smileys_state_is_set_with_faces_and_saved(host_page, smoke):
    page = host_page
    stage = _maze_stage(smoke.tournament)
    use_the_2027_rules(stage)
    map_ = open_maze(page, stage, maze_doc(walls=[(2, 0, 0, "west")]))
    tool(page, "element")
    page.locator('[data-type="smiley"]').click()
    tile(page, 1, 0).click(position={"x": 26, "y": 40})  # near the south edge
    expect(page.locator('.maze-mark[data-type="smiley"]')).to_have_count(1)
    inspector = page.locator("[data-builder-inspector]")
    option = inspector.get_by_role("button", name="Unharmed")
    expect(option.locator("svg.maze-face")).to_be_visible()
    option.click()
    expect(option).to_have_attribute("aria-pressed", "true")
    expect(page.locator('.maze-mark[data-type="smiley"]')).to_have_attribute(
        "title", "Smiley victim (unharmed)"
    )
    page.get_by_role("button", name="Save map").click()
    expect(page.get_by_text("Map saved.")).to_be_visible()
    (smiley,) = saved_elements(map_)
    assert (smiley["type"], smiley["edge"], smiley["attrs"]["state"]) == (
        "smiley",
        "south",
        "unharmed",
    )


def use_the_2027_rules(stage):
    """The 2027 layout has the Smiley and the Cognitive target (2026 has the letters)."""
    rule_set = rule_set_for(stage)
    rule_set.year = 2027
    rule_set.layout = {}  # none stored: the starter of the year
    rule_set.save()


def test_a_cognitive_target_is_generated_for_a_state_and_follows_its_rings(host_page, smoke):
    page = host_page
    stage = _maze_stage(smoke.tournament)
    use_the_2027_rules(stage)
    open_maze(page, stage, maze_doc(walls=[(1, 0, 0, "west")]))
    tool(page, "element")
    page.locator('[data-type="cognitive"]').click()
    tile(page, 0, 0).click(position={"x": 26, "y": 46})
    readout = page.locator(".rings-readout")
    expect(readout).to_have_text("Sum 0: Unharmed")
    expect(page.locator("[data-targets-pdf]")).to_be_visible()
    # a ring by hand: the colours go black, red, yellow, green, blue; a green ring is worth 1
    page.get_by_role("button", name=re.compile("^Ring 1: Yellow")).click()
    expect(readout).to_have_text("Sum 1: Stable")
    page.get_by_role("button", name=re.compile("^Ring 1: Green")).click()
    expect(readout).to_have_text("Sum 2: Harmed")
    page.locator("[data-generate='fake']").click()
    expect(readout).to_contain_text("Fake")
    page.locator("[data-generate='stable']").click()
    expect(readout).to_have_text("Sum 1: Stable")
    page.locator("[data-regenerate]").click()
    expect(readout).to_have_text("Sum 1: Stable")
    page.locator("[data-generate='harmed']").click()
    expect(readout).to_have_text("Sum 2: Harmed")
    expect(page.locator("[data-builder-inspector]")).to_contain_text("Harmed")


def test_the_flag_that_declares_the_tile_kind_decides_whether_floating_tiles_are_shown(
    host_page, smoke
):
    """Border walls only: the start tile counts as walled, its diagonal neighbour is linear and 8
    of the 25 tiles float. A rule set whose types declare no linear / floating shows none of it."""
    page = host_page
    stage = _maze_stage(smoke.tournament)
    open_maze(page, stage, maze_doc(size=(5, 5, 1)))
    floating = page.locator(".maze-tile.is-floating")
    expect(floating).to_have_count(8)
    expect(floating.first.locator(".maze-floating-label")).to_have_text("Floating")
    expect(page.locator("[data-maze-reachable-status]")).to_have_text(
        "17 linear · 8 floating · 0 black"
    )
    edge(page, 1, 1, "west").click()  # a wall that joins the start tile's walls
    expect(floating).to_have_count(7)
    expect(page.locator("[data-maze-reachable-status]")).to_have_text(
        "18 linear · 7 floating · 0 black"
    )

    rule_set = rule_set_for(stage)
    layout = rule_set.effective_layout()
    for element_type in layout["element_types"]:
        element_type["attributes"] = [
            a for a in element_type["attributes"] if a["source"] != "computed:tile_kind"
        ]
    rule_set.layout = layout
    rule_set.save()
    page.reload()
    expect(page.locator(".maze-tile").first).to_be_visible()
    expect(page.locator(".maze-tile.is-floating")).to_have_count(0)
    expect(page.locator("[data-maze-reachable-status]")).to_have_text("")


def test_the_keyboard_alone_places_walls_and_elements_and_keeps_the_focus(host_page, smoke):
    page = host_page
    map_ = open_maze(page, _maze_stage(smoke.tournament), maze_doc())
    tile(page, 0, 0).focus()
    page.keyboard.press("ArrowRight")
    expect(tile(page, 1, 0)).to_be_focused()
    page.keyboard.press("Shift+ArrowRight")  # the wall tool: the east edge of the tile
    expect(edge(page, 2, 0, "west")).to_have_class(re.compile("is-wall"))
    expect(tile(page, 1, 0)).to_be_focused()
    page.keyboard.press("e")
    page.keyboard.press("1")  # the first type of the palette
    expect(page.locator("[data-elements-palette] [aria-pressed='true']")).to_have_count(1)
    page.keyboard.press("Enter")
    expect(page.locator(".maze-mark[data-type]")).to_have_count(1)
    expect(tile(page, 1, 0)).to_be_focused()
    expect(tile(page, 1, 0)).to_have_attribute(
        "aria-label", re.compile(r"^Tile \(2, 1\): Checkpoint")
    )
    page.keyboard.press("Delete")
    expect(page.locator(".maze-mark[data-type]")).to_have_count(0)
    expect(page.locator("[data-maze-grid] [tabindex='0']")).to_have_count(1)
    page.get_by_role("button", name="Save map").click()
    expect(page.get_by_text("Map saved.")).to_be_visible()
    assert saved_elements(map_) == []


def test_one_undo_stack_covers_a_wall_and_a_placement(host_page, smoke):
    page = host_page
    open_maze(page, _maze_stage(smoke.tournament), maze_doc())
    drag(page, edge(page, 1, 1, "west"), edge(page, 1, 2, "west"))
    expect(walls_of(page)).to_have_count(2)
    tool(page, "element")
    page.locator("[data-elements-palette] button").first.click()
    tile(page, 3, 2).click()
    expect(page.locator(".maze-mark[data-type]")).to_have_count(1)
    page.keyboard.press("Control+z")
    expect(page.locator(".maze-mark[data-type]")).to_have_count(0)
    expect(walls_of(page)).to_have_count(2)
    page.keyboard.press("Control+z")
    expect(walls_of(page)).to_have_count(0)
    expect(page.get_by_role("button", name="Undo")).to_be_disabled()
    page.keyboard.press("Control+y")
    page.keyboard.press("Control+y")
    expect(walls_of(page)).to_have_count(2)
    expect(page.locator(".maze-mark[data-type]")).to_have_count(1)


def test_a_block_is_copied_turned_and_pasted_with_its_walls(host_page, smoke):
    page = host_page
    open_maze(
        page, _maze_stage(smoke.tournament), maze_doc(walls=[(1, 0, 0, "west")], start=(4, 3, 0))
    )
    tool(page, "select")
    drag(page, tile(page, 0, 0), tile(page, 1, 1))
    expect(page.locator(".maze-tile.is-selected")).to_have_count(4)
    page.keyboard.press("Control+c")
    tile(page, 3, 1).focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Control+v")
    expect(edge(page, 4, 1, "west")).to_have_class(re.compile("is-wall"))
    page.keyboard.press(
        "r"
    )  # a quarter turn clockwise: a vertical wall in the top row becomes horizontal
    expect(edge(page, 4, 1, "west")).not_to_have_class(re.compile("is-wall"))
    expect(walls_of(page)).to_have_count(2)


def test_a_check_selects_and_highlights_the_tiles_it_names(host_page, smoke):
    page = host_page
    open_maze(
        page, _maze_stage(smoke.tournament), maze_doc(size=(3, 1, 1), walls=[(1, 0, 0, "west")])
    )
    check = page.get_by_role("button", name=re.compile("can't be reached from the start"))
    expect(check).to_be_visible()
    check.click()
    expect(page.locator(".maze-tile.is-flagged")).to_have_count(2)
    expect(check).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(page.locator(".maze-tile.is-flagged")).to_have_count(0)


def test_a_map_with_judged_runs_cannot_be_drawn_on_and_offers_a_duplicate(host_page, smoke):
    page = host_page
    stage = _maze_stage(smoke.tournament)
    map_ = open_maze(page, stage, maze_doc())
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    page.reload()
    expect(page.get_by_role("alert").filter(has_text="judged runs")).to_be_visible()
    expect(page.get_by_role("button", name="Save map")).to_be_disabled()
    expect(page.locator(".builder-workbench")).to_have_attribute("inert", "")
    expect(walls_of(page)).to_have_count(0)
    page.get_by_role("button", name="Duplicate map").click()
    expect(page).to_have_url(re.compile(rf"/maps/(?!{map_.pk}/)\d+/edit/$"))


def test_the_guide_points_at_the_tools_one_step_at_a_time(host_page, smoke):
    page = host_page
    open_maze(page, _maze_stage(smoke.tournament), maze_doc())
    page.get_by_role("button", name="Guide").click()
    guide = page.locator("[data-guide]")
    expect(guide).to_be_visible()
    expect(page.locator(".builder-tools")).to_have_class(re.compile("is-tour-target"))
    guide.get_by_role("button", name="Next").click()
    expect(page.locator("[data-tool='wall']")).to_have_class(re.compile("is-tour-target"))
    guide.get_by_role("button", name="Close").click()
    expect(page.locator(".is-tour-target")).to_have_count(0)


def test_an_element_the_rules_do_not_know_stays_on_the_map_as_not_linked_until_removed(
    host_page, smoke
):
    page = host_page
    map_ = open_maze(
        page, _maze_stage(smoke.tournament), maze_doc(elements=[("warp", 2, 1, 0, None, {})])
    )
    mark = page.locator(".maze-mark.is-unknown")
    expect(mark).to_have_text("?")
    page.get_by_role("button", name="Save map").click()
    expect(page.get_by_text("Map saved.")).to_be_visible()
    assert [e["type"] for e in saved_elements(map_)] == ["warp"]  # kept, not dropped
    tool(page, "tile")
    mark.click()
    inspector = page.locator("[data-builder-inspector]")
    expect(inspector).to_contain_text("Not linked: warp")
    inspector.get_by_role("button", name="Remove from the map").click()
    expect(mark).to_have_count(0)
