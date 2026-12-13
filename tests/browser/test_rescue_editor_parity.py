"""The editor core's browser half answers what the Python answers, on the Python's own fixtures
(``rescue/tests/fixtures``): the same placement refusals and results, the same Line route, evacuation
zone and neighbour check, the same linear and floating tiles, the same ring states. A rule is tested once in
Python (``rescue/tests/``); here only that the JavaScript twin agrees."""

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parents[2] / "rescue/tests/fixtures"
SCRIPTS = [
    "rescue_cognitive_rings",
    "rescue_maze_linear",
    "rescue_editor_doc",
    "rescue_editor_place",
    "rescue_editor_line",
    "rescue_editor_route",
    "rescue_maze_overlay",
]


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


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


def test_maze_placement_gives_the_pythons_results_and_sentences(twin):
    data = fixture("maze_placement")
    assert twin.evaluate(PLACEMENT, {"cases": data["cases"]}) == []


def test_line_placement_gives_the_pythons_results_and_sentences(twin):
    data = fixture("line_placement")
    assert twin.evaluate(PLACEMENT, {"cases": data["cases"], "palette": data["palette"]}) == []


def test_the_line_route_is_the_pythons_on_every_case(twin):
    cases = fixture("line_route")["cases"]
    wrong = twin.evaluate(
        STABLE
        + "(cases) => cases.filter((c) => stable(window.RCJEditor.route.route(c.doc)) !== stable(c.route))"
        ".map((c) => c.name)",
        cases,
    )
    assert wrong == []


def test_the_evacuation_zone_is_the_pythons_flood_on_every_case(twin):
    cases = fixture("line_zone")["cases"]
    wrong = twin.evaluate(
        "(cases) => cases.filter((c) => JSON.stringify(Array.from(window.RCJEditor.route.zoneTiles(c.doc)).sort()) "
        "!== JSON.stringify(c.tiles)).map((c) => c.name)",
        cases,
    )
    assert wrong == []


def test_neighbours_meet_where_the_python_says_they_do(twin):
    data = fixture("line_neighbours")
    assert len(data["cases"]) > 1000
    pairs = twin.evaluate(
        """({cases, designs}) => cases.filter((c) => window.RCJEditor.route.neighboursMatch(
          designs[c.a], c.ra, c.ma, designs[c.b], c.rb, c.mb, c.direction) !== c.match).length""",
        data,
    )
    docs = twin.evaluate(
        STABLE
        + """({docs}) => docs.filter((d) => stable(window.RCJEditor.route.mismatches(d.doc)
          .map((m) => [m.tile, m.other, m.side])) !== stable(d.mismatches)).length""",
        data,
    )
    assert (pairs, docs) == (0, 0)


def test_linear_and_reachable_tiles_are_the_pythons_on_the_walls_of_a_document(twin):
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


def test_every_ring_pattern_gives_the_pythons_state(twin):
    data = fixture("rings")
    wrong = twin.evaluate(
        """({rule, patterns}) => patterns.filter(([p, state]) =>
          window.RCJRings.state(p.split(''), rule) !== state).length""",
        data,
    )
    assert wrong == 0
