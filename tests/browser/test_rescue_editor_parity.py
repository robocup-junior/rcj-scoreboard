"""The editor core's browser half answers what the Python answers, on the Python's own fixtures
(``rescue/tests/fixtures``): the same placement refusals and results, the same Line route, evacuation
zone and neighbour check, the same linear and floating tiles, the same ring states. A rule is tested once in
Python (``rescue/tests/``); here only that the JavaScript twin agrees."""

import itertools
import json
from pathlib import Path

import pytest

from rescue.elements.seeds import COGNITIVE_RINGS
from rescue.maps.rings import rings_state
from rescue.maps.tile_library import connections
from rescue.tests import fixture_io

SCRIPTS = [
    "i18n",
    "rescue_tile_geom",
    "rescue_cognitive_rings",
    "rescue_maze_linear",
    "rescue_editor_doc",
    "rescue_editor_place",
    "rescue_editor_line",
    "rescue_editor_route",
    "rescue_maze_overlay",
]


fixture = fixture_io.load

FIXTURES = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/maze_linear.json").read_text("utf-8")
)

# Draws each fixture map as the CMS tests do (walls, start tile flag, black tiles, elevators), runs the
# port and returns the names of the cases whose linear or reachable rows differ.
DIFFERENT_CASES = """
(cases) => cases.filter((c) => {
  const cells = {};
  const width = (c.floors[0][0].length - 1) / 2, length = (c.floors[0].length - 1) / 2;
  c.floors.forEach((rows, z) => {
    rows.forEach((row, y) => [...row].forEach((ch, x) => {
      if (ch === '-' || ch === '|') cells[`${x},${y},${z}`] = {isWall: true};
    }));
    for (let y = 1; y < 2 * length; y += 2) for (let x = 1; x < 2 * width; x += 2) {
      const key = `${x},${y},${z}`;
      cells[key] = {isTile: true, tile: {black: rows[y][x] === 'B', start: rows[y][x] === 'S', changeFloorTo: c.elevators[key] ?? z}};
    }
  });
  const state = {cells, width, length, height: c.floors.length};
  window.MazeLinear.recalculate(state);
  const rows = (mark) => c.floors.map((_, z) => {
    const out = [];
    for (let y = 1; y < 2 * length; y += 2) {
      let row = '';
      for (let x = 1; x < 2 * width; x += 2) row += mark(state.cells[`${x},${y},${z}`]);
      out.push(row);
    }
    return out;
  });
  const linear = rows((cell) => (cell.isLinear ? 'L' : '.'));
  const reachable = rows((cell) => (cell.tile.reachable ? 'R' : '.'));
  return JSON.stringify([linear, reachable]) !== JSON.stringify([c.linear, c.reachable]);
}).map((c) => c.name)
"""


@pytest.fixture
def twin(host_page, live_server):
    for name in SCRIPTS:
        host_page.add_script_tag(url=f"{live_server.url}/static/js/{name}.js")
    return host_page


# Sorted, key-ordered text: two documents that mean the same compare equal.
STABLE = """
const stable = (v) => JSON.stringify(v, (k, x) => x && typeof x === 'object' && !Array.isArray(x)
  ? Object.keys(x).sort().reduce((o, key) => { o[key] = x[key]; return o; }, {}) : x);
const canon = (part) => Array.isArray(part) ? part.slice().sort((a, b) => stable(a) < stable(b) ? -1 : 1) : part;
"""

PLACEMENT = (
    STABLE
    + """
({cases, palette}) => cases.filter((c) => {
  const doc = JSON.parse(JSON.stringify(c.doc));
  const E = window.RCJEditor;
  let error = null;
  try {
    if (palette) {
      if (c.op === 'place_tile') E.line.ops.place_tile(doc, palette, ...c.args);
      else E.line.ops[c.op](doc, ...c.args);
    } else E.place.maze[c.op](doc, ...c.args);
  } catch (e) { if (!(e instanceof E.doc.PlacementError)) throw e; error = e.message; }
  if (c.expect.error !== undefined) return error !== c.expect.error;
  if (error) return true;
  // the browser adds the ways through a design (routes) that the file does not keep
  const bare = (v) => Array.isArray(v) ? v.map(bare) : v && typeof v === 'object'
    ? Object.fromEntries(Object.entries(v).filter(([k]) => k !== 'routes').map(([k, x]) => [k, bare(x)])) : v;
  return Object.keys(c.expect.doc).some((k) => stable(canon(bare(doc[k]))) !== stable(canon(c.expect.doc[k])));
}).map((c) => c.name)
"""
)


def check_maze_placement_gives_the_pythons_results_and_sentences(twin):
    data = fixture("maze_placement")
    assert twin.evaluate(PLACEMENT, {"cases": data["cases"]}) == []


def check_line_placement_gives_the_pythons_results_and_sentences(twin):
    data = fixture("line_placement")
    assert twin.evaluate(PLACEMENT, {"cases": data["cases"], "palette": data["palette"]}) == []


def check_the_line_route_is_the_pythons_on_every_case(twin):
    cases = fixture("line_route")["cases"]
    wrong = twin.evaluate(
        STABLE
        + "(cases) => cases.filter((c) => stable(window.RCJEditor.route.route(c.doc)) !== stable(c.route))"
        ".map((c) => c.name)",
        cases,
    )
    assert wrong == []


def check_the_evacuation_zone_is_the_pythons_flood_on_every_case(twin):
    cases = fixture("line_zone")["cases"]
    wrong = twin.evaluate(
        "(cases) => cases.filter((c) => JSON.stringify(Array.from(window.RCJEditor.route.zoneTiles(c.doc)).sort()) "
        "!== JSON.stringify(c.tiles)).map((c) => c.name)",
        cases,
    )
    assert wrong == []


def _neighbour_pairs(designs):
    """Every tile beside every tile, each turned and mirrored every way, on each side, with the
    answer :func:`connections.neighbours_match` gives."""
    placed = list(itertools.product(designs, (0, 90, 180, 270), (False, True)))
    docs = {k: connections.document_design(v) for k, v in designs.items()}
    return [
        [
            a,
            b,
            ra,
            ma,
            rb,
            mb,
            side,
            connections.neighbours_match(docs[a], ra, ma, docs[b], rb, mb, side),
        ]
        for (a, ra, ma), (b, rb, mb) in itertools.product(placed, placed)
        for side in ("north", "east", "south", "west")
    ]


def check_neighbours_meet_where_the_python_says_they_do(twin):
    data = fixture("line_neighbours")
    pairs = _neighbour_pairs(data["designs"])
    assert len(pairs) > 1000
    wrong_pairs = twin.evaluate(
        """({pairs, designs}) => pairs.filter(([a, b, ra, ma, rb, mb, side, match]) =>
          window.RCJEditor.route.neighboursMatch(designs[a], ra, ma, designs[b], rb, mb, side) !== match).length""",
        {"pairs": pairs, "designs": data["designs"]},
    )
    wrong_docs = twin.evaluate(
        STABLE
        + """({docs}) => docs.filter((d) => stable(window.RCJEditor.route.mismatches(d.doc)
          .map((m) => [m.tile, m.other, m.side])) !== stable(d.mismatches)).length""",
        data,
    )
    assert (wrong_pairs, wrong_docs) == (0, 0)


def check_linear_and_reachable_tiles_are_the_pythons_on_the_walls_of_a_document(twin):
    cases = fixture("maze_analysis")["cases"]
    wrong = twin.evaluate(
        """(cases) => cases.map((c, i) => {
          const a = window.RCJMazeOverlay.analyse(c.doc);
          const same = (got, want) => JSON.stringify([...got].sort()) === JSON.stringify(want);
          return same(a.linear, c.linear) && same(a.reachable, c.reachable) ? -1 : i;
        }).filter((i) => i >= 0)""",
        cases,
    )
    assert wrong == []


def check_every_ring_pattern_gives_the_pythons_state(twin):
    colours, count = COGNITIVE_RINGS["colours"], COGNITIVE_RINGS["count"]
    patterns = [
        ["".join(p), rings_state(list(p), COGNITIVE_RINGS)]
        for p in itertools.product(colours, repeat=count)
    ]
    wrong = twin.evaluate(
        """({rule, patterns}) => patterns.filter(([p, state]) =>
          window.RCJRings.state(p.split(''), rule) !== state).length""",
        {"rule": COGNITIVE_RINGS, "patterns": patterns},
    )
    assert wrong == 0


def check_the_marker_snap_is_the_pythons_on_every_case(twin):
    wrong = twin.evaluate(
        """(cases) => cases.filter((c) => {
          const got = window.RCJTileGeom.snapMarker(c.shapes, c.pointer);
          if (!c.expect || !got) return (got === null) !== (c.expect === null);
          return got.angle !== c.expect.angle || got.side !== c.expect.side
            || Math.abs(got.point[0] - c.expect.point[0]) > 0.01
            || Math.abs(got.point[1] - c.expect.point[1]) > 0.01;
        }).map((c) => c.name)""",
        fixture("marker_snap")["cases"],
    )
    assert wrong == []


def check_the_browser_port_of_the_cms_linear_calculation_matches_on_every_fixture(twin):
    """static/js/rescue_maze_linear.js gives what the CMS's own mazeLinear.js computes, on the maps
    ``rescue/tests/test_maze_linear.py`` checks the Python port with (the same fixtures file)."""
    assert len(FIXTURES["cases"]) >= 70
    assert twin.evaluate(DIFFERENT_CASES, FIXTURES["cases"]) == []


CHECKS = [
    check_maze_placement_gives_the_pythons_results_and_sentences,
    check_line_placement_gives_the_pythons_results_and_sentences,
    check_the_line_route_is_the_pythons_on_every_case,
    check_the_evacuation_zone_is_the_pythons_flood_on_every_case,
    check_neighbours_meet_where_the_python_says_they_do,
    check_linear_and_reachable_tiles_are_the_pythons_on_the_walls_of_a_document,
    check_every_ring_pattern_gives_the_pythons_state,
    check_the_marker_snap_is_the_pythons_on_every_case,
    check_the_browser_port_of_the_cms_linear_calculation_matches_on_every_fixture,
]


def test_the_javascript_twin_agrees_with_the_python(twin):
    """One page, every check in turn: a failure's traceback names the check."""
    for check in CHECKS:
        check(twin)
