"""The browser's port of the CMS's linear / floating calculation (static/js/rescue_maze_linear.js)
gives what the CMS's own mazeLinear.js computes, on the maps ``rescue/tests/test_maze_linear.py``
checks the Python port with (the same fixtures file): both ports must give the same answer."""

import json
from pathlib import Path

FIXTURES = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/maze_linear.json").read_text("utf-8")
)

# Draws each fixture map as the CMS tests do (walls, start tile, black tiles, elevators), runs the
# port and returns the names of the cases whose linear or reachable rows differ.
DIFFERENT_CASES = """
(cases) => cases.filter((c) => {
  const cells = {}; let startTile = {x: 0, y: 0, z: 0};
  const width = (c.floors[0][0].length - 1) / 2, length = (c.floors[0].length - 1) / 2;
  c.floors.forEach((rows, z) => {
    rows.forEach((row, y) => [...row].forEach((ch, x) => {
      if (ch === '-' || ch === '|') cells[`${x},${y},${z}`] = {isWall: true};
    }));
    for (let y = 1; y < 2 * length; y += 2) for (let x = 1; x < 2 * width; x += 2) {
      const key = `${x},${y},${z}`;
      cells[key] = {isTile: true, tile: {black: rows[y][x] === 'B', changeFloorTo: c.elevators[key] ?? z}};
      if (rows[y][x] === 'S') startTile = {x, y, z};
    }
  });
  const state = {cells, startTile, width, length, height: c.floors.length};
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


def test_the_browser_port_matches_the_cms_on_every_fixture(host_page, live_server):
    page = host_page
    page.add_script_tag(url=f"{live_server.url}/static/js/rescue_maze_linear.js")
    assert len(FIXTURES["cases"]) >= 70
    assert page.evaluate(DIFFERENT_CASES, FIXTURES["cases"]) == []
