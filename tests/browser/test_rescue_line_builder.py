"""The Line builder in a real browser: what only JavaScript, focus and layout show.

The rules of placing are ``rescue/tests/test_line_placement.py``'s; the browser's twin answers the
same cases here. The tile set, the checks and the page's data are ``rescue/tests/test_map_builder_line.py``'s.
"""

import json
import re
from pathlib import Path

from playwright.sync_api import expect

from rescue.maps import format as map_format
from rescue.models import RescueMap, RescueRun, RescueTileDesign
from rescue.rules.layout.element_types import standard_types
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.line_map_helpers import library_designs, line_doc
from rescue.tests.views_helpers import _run_stage
from tests.browser.map_builder import edge, open_editor, tile, tool, walls_of

FIXTURE = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/line_placement.json").read_text("utf-8")
)

# Runs every shared placement case with the browser's model; returns the names of the cases that
# answer differently from the fixture (and so from rescue/maps/line_placement.py).
DIFFERENT_PLACEMENTS = """
({cases, palette, types}) => {
  const L = window.RCJLineModel;
  const T = L.typeMap(types);
  const canon = (v) => JSON.stringify(v, (k, x) => (x && typeof x === 'object' && !Array.isArray(x)
    ? Object.fromEntries(Object.keys(x).sort().map((key) => [key, x[key]])) : x));
  const part = (v) => (Array.isArray(v) ? v.slice().sort((a, b) => (canon(a) < canon(b) ? -1 : 1)) : v);
  const ops = {
    place_tile: (d, ...a) => L.placeTile(d, palette, ...a),
    rotate_tile: (d, ...a) => L.rotateTile(d, ...a),
    remove_tile: (d, ...a) => L.removeTile(d, ...a),
    set_start: (d, ...a) => L.setStart(d, ...a),
    clear_start: (d, ...a) => L.clearStart(d, ...a),
    set_level: (d, ...a) => L.setLevel(d, ...a),
    place_element: (d, ...a) => L.placeElement(d, T, ...a),
    remove_element: (d, ...a) => L.removeElement(d, T, ...a),
    set_wall: (d, ...a) => L.setWall(d, ...a),
  };
  return cases.filter((c) => {
    const doc = JSON.parse(JSON.stringify(c.doc));
    try {
      ops[c.op](doc, ...c.args);
    } catch (error) {
      return !(error instanceof L.PlacementError) || error.message !== c.expect.error;
    }
    if ('error' in c.expect) return true;
    return Object.keys(c.expect.doc).some((k) => canon(part(doc[k])) !== canon(part(c.expect.doc[k])));
  }).map((c) => c.name);
}
"""

# The designs a map carries itself: the line goes west to east; the zone has no line.
CARRIED = {
    "h": {"image": "tile-0.png", "paths": {"west": "east", "east": "west"}},
    "zone": {"image": "ev1.png", "paths": {}, "zone": True},
}


def empty_doc(width=3, length=1, floors=1):
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "line",
            "name": "Builder line",
            "size": {"width": width, "length": length, "floors": floors},
        }
    )


def open_line(page, stage, doc=None, **extra):
    doc = doc or empty_doc()
    size = doc["size"]
    map_ = RescueMapFactory(
        stage=stage,
        name="Builder line",
        width=size["width"],
        length=size["length"],
        height=size["floors"],
        definition=doc,
        **extra,
    )
    open_editor(page, stage, map_)
    expect(page.locator(".maze-tile").first).to_be_visible()
    return map_


def chip(page, name):
    return page.locator("[data-design-palette] [data-design]").filter(has_text=name)


def mode(page, name):
    page.locator(f'[data-tile-mode="{name}"]').click()


def saved(map_):
    return RescueMap.objects.get(pk=map_.pk).definition


def without_input(stage, type_id):
    """The stage's rule set with the input that scores ``type_id`` taken away."""
    rule_set = rule_set_for(stage)
    layout = rule_set.effective_layout()
    node = next(t for t in layout["element_types"] if t["id"] == type_id)["scored_by"]["input"]
    graph = rule_set.definition
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != node]
    graph["links"] = [
        link for link in graph["links"] if node not in (link["from"]["node"], link["to"]["node"])
    ]
    rule_set.save()


def test_the_browsers_model_answers_the_servers_placing_cases(host_page, live_server):
    page = host_page
    page.goto(live_server.url + "/")
    for script in ("rescue_cognitive_rings", "rescue_map_model", "rescue_line_model"):
        page.add_script_tag(url=f"{live_server.url}/static/js/{script}.js")
    assert len(FIXTURE["cases"]) >= 40
    arguments = {
        "cases": FIXTURE["cases"],
        "palette": FIXTURE["palette"],
        "types": list(standard_types("line").values()),
    }
    assert page.evaluate(DIFFERENT_PLACEMENTS, arguments) == []


def test_a_design_is_placed_turned_by_clicking_again_and_by_r_and_numbered_on_the_route(
    host_page, smoke
):
    page = host_page
    stage = _run_stage(smoke.tournament)
    library_designs(stage)
    map_ = open_line(page, stage)
    chip(page, "Straight").click()
    tile(page, 0, 0).click()
    expect(tile(page, 0, 0).locator("img.line-design")).to_be_visible()
    mode(page, "start")
    tile(page, 0, 0).click()
    mode(page, "design")
    step = tile(page, 0, 0).locator(".line-step")
    expect(step).to_have_text("1←")  # in from the east, out through the west
    expect(page.locator("[data-line-route] li")).to_contain_text("(1, 1)")
    expect(page.locator("[data-line-route] li")).to_contain_text("east → west")
    expect(page.locator("[data-line-end]")).to_have_text("Leaves the line at (1, 1).")

    tile(page, 0, 0).click()  # the same design again turns it a quarter
    expect(step).to_have_text("1↓")
    expect(page.locator("[data-line-route] li")).to_contain_text("north → south")
    page.keyboard.press("r")
    expect(step).to_have_text("1←")  # half a turn: the line runs west to east again
    page.get_by_role("button", name="Save map").click()
    expect(page.get_by_text("Map saved.")).to_be_visible()
    (placed,) = saved(map_)["tiles"]
    assert (placed["rotation"], saved(map_)["start"]) == (180, {"x": 0, "y": 0, "z": 0})
    assert list(saved(map_)["tile_set"]["designs"]) == [placed["design"]]


def test_an_element_counts_up_with_each_click_and_goes_down_with_shift(host_page, smoke):
    page = host_page
    map_ = open_line(page, _run_stage(smoke.tournament), line_doc(["h* h"], extra_designs=CARRIED))
    tool(page, "element")
    obstacle = page.locator('[data-elements-palette] [data-type="obstacle"]')
    obstacle.click()
    tile(page, 1, 0).click()
    tile(page, 1, 0).click()
    expect(tile(page, 1, 0).locator(".maze-mark")).to_have_text("OBS\u00d72")
    expect(obstacle.locator(".count")).to_have_text("2")
    expect(page.locator("[data-line-route] li").nth(1)).to_contain_text("Obstacle \u00d72")
    tile(page, 1, 0).click(modifiers=["Shift"])
    expect(obstacle.locator(".count")).to_have_text("1")
    tile(page, 1, 0).click()
    page.keyboard.press("Delete")
    page.keyboard.press("Delete")
    expect(page.locator(".maze-mark")).to_have_count(0)
    tile(page, 0, 0).click()
    page.get_by_role("button", name="Save map").click()
    expect(page.get_by_text("Map saved.")).to_be_visible()
    assert [e["type"] for e in saved(map_)["elements"]] == ["obstacle"]


def test_a_design_the_rule_set_has_no_input_for_says_so_in_the_inspector(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    library_designs(stage)
    without_input(stage, "gap")
    open_line(page, stage)
    chip(page, "Gap tile").click()
    tile(page, 0, 0).click()
    inspector = page.locator("[data-builder-inspector]")
    expect(inspector).to_contain_text("Gap tile")
    expect(inspector).to_contain_text("not available with the current rule set")
    chip(page, "Straight").click()
    tile(page, 1, 0).click()
    expect(inspector).to_contain_text("Straight")
    expect(inspector.locator("[data-design-note]")).to_have_count(0)


def test_the_tile_set_decides_which_designs_the_palette_offers_and_undo_takes_it_back(
    host_page, smoke
):
    page = host_page
    stage = _run_stage(smoke.tournament)
    library_designs(stage)
    RescueTileDesign.objects.create(
        name="Untagged", kind=RescueTileDesign.Kind.IMAGE, image="tile-0.png"
    )
    map_ = open_line(page, stage)
    tiles = page.locator("[data-tile-set]")
    expect(tiles).to_have_attribute("data-tile-set", "tagged")
    expect(chip(page, "Untagged")).to_have_count(0)
    tiles.get_by_role("button", name="All tiles usable").click()
    expect(chip(page, "Untagged")).to_have_count(1)
    page.keyboard.press("Control+z")
    expect(chip(page, "Untagged")).to_have_count(0)
    page.keyboard.press("Control+y")
    page.get_by_role("button", name="Save map").click()
    expect(page.get_by_text("Map saved.")).to_be_visible()
    assert saved(map_)["tile_set"]["id"] == "all"


def test_a_wall_goes_only_on_an_edge_of_the_evacuation_zone(host_page, smoke):
    page = host_page
    open_line(
        page,
        _run_stage(smoke.tournament),
        line_doc(["h* zone", "h h"], extra_designs=CARRIED),
    )
    tool(page, "wall")
    status = page.locator("[data-builder-status]")
    edge(page, 0, 1, "north").click()  # between two ordinary tiles
    expect(status).to_have_text("A wall can only go on an edge that touches the evacuation zone.")
    expect(walls_of(page)).to_have_count(0)
    edge(page, 0, 0, "north").click()
    expect(status).to_have_text("The outer edge of the map can't have a wall.")
    edge(page, 1, 1, "north").click()  # under the zone tile
    expect(edge(page, 1, 1, "north")).to_have_class(re.compile("is-wall"))


def test_one_undo_stack_covers_a_tile_and_a_wall(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    library_designs(stage)
    open_line(page, stage, line_doc(["zone ."], extra_designs=CARRIED))
    chip(page, "Straight").click()
    tile(page, 1, 0).click()
    tool(page, "wall")
    edge(page, 1, 0, "west").click()
    expect(walls_of(page)).to_have_count(1)
    placed = page.locator(".maze-tile.has-design")
    expect(placed).to_have_count(2)
    page.keyboard.press("Control+z")
    expect(walls_of(page)).to_have_count(0)
    expect(placed).to_have_count(2)
    page.keyboard.press("Control+z")
    expect(placed).to_have_count(1)
    expect(page.get_by_role("button", name="Undo")).to_be_disabled()
    page.keyboard.press("Control+y")
    page.keyboard.press("Control+y")
    expect(placed).to_have_count(2)
    expect(walls_of(page)).to_have_count(1)


def test_a_map_with_judged_runs_cannot_be_built_on_and_offers_a_duplicate(host_page, smoke):
    page = host_page
    stage = _run_stage(smoke.tournament)
    map_ = open_line(page, stage, line_doc(["h* h"], extra_designs=CARRIED))
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    page.reload()
    expect(page.get_by_role("alert").filter(has_text="judged runs")).to_be_visible()
    expect(page.get_by_role("button", name="Save map")).to_be_disabled()
    expect(page.locator(".builder-workbench")).to_have_attribute("inert", "")
    page.get_by_role("button", name="Duplicate map").click()
    expect(page).to_have_url(re.compile(rf"/maps/(?!{map_.pk}/)\d+/edit/$"))
