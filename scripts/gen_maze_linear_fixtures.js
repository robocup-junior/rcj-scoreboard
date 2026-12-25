// Regenerates rescue/tests/fixtures/maze_linear.json: what the Rescue CMS's own mazeLinear.js (MIT)
// computes for 78 maps. Both ports (rescue/maps/maze_linear.py, static/js/rescue_maze_overlay.js)
// are tested against that file, so it must come from the CMS file, not from either port.
//
//   curl -sL https://raw.githubusercontent.com/robocup-junior/rcj-rescue-cms/b36fd4ad55fa148734f1c5bb7ad2c79ca8cad66c/public/javascripts/admin/mapEditor/mazeLinear.js -o /tmp/mazeLinear.js
//   node scripts/gen_maze_linear_fixtures.js /tmp/mazeLinear.js rescue/tests/fixtures/maze_linear.json
//
// The 8 named maps are the CMS test cases (test/mazeLinear.test.js) and two variants of them; the other 70 are
// drawn by a seeded generator (seed 20261210), so a run gives the same file byte for byte.
const fs = require('fs');
const [cmsFile, outFile] = process.argv.slice(2);
if (!cmsFile || !outFile) throw new Error('usage: node gen_maze_linear_fixtures.js <CMS mazeLinear.js> <output.json>');
const MazeLinear = require(require('path').resolve(cmsFile));

const OPEN_5x5 = ['+-+-+-+-+-+', '|S        |', '+ + + + + +', '|         |', '+ + + + + +', '|         |', '+ + + + + +', '|         |', '+ + + + + +', '|         |', '+-+-+-+-+-+'];
function with_(rows, edits) { const r = [...rows]; for (const [i, s] of Object.entries(edits)) r[i] = s; return r; }
const cases = [];
const add = (name, floors, elevators = {}) => cases.push({ name, floors, elevators });
add('open 5x5: outer ring linear, middle floating', [OPEN_5x5]);
add('walls joined to the outer wall make the tiles next to them linear', [['+-+-+-+-+-+', '|S  |     |', '+ + + + + +', '|   |     |', '+ + +-+ + +', '|         |', '+ + + + + +', '|         |', '+ + + + + +', '|         |', '+-+-+-+-+-+']]);
add('walls that do not touch the outer wall stay floating', [['+-+-+-+-+-+', '|S        |', '+ + + + + +', '|         |', '+ + + + + +', '|   |     |', '+ + +-+ + +', '|         |', '+ + + + + +', '|         |', '+-+-+-+-+-+']]);
add('a black tile counts as walled', [with_(OPEN_5x5, { 1: '|S   B    |' })]);
add('tiles closed off by walls are not reachable', [with_(OPEN_5x5, { 8: '+ + + + +-+', 9: '|       | |' })]);
add('an elevator makes the other floor reachable', [['+-+-+', '|S  |', '+-+-+'], ['+-+-+', '|   |', '+-+-+']], { '3,1,0': 1, '3,1,1': 0 });
add('without an elevator the other floor is not reachable', [['+-+-+', '|S  |', '+-+-+'], ['+-+-+', '|   |', '+-+-+']]);
add('no start tile: nothing is calculated', [with_(OPEN_5x5, { 1: '|         |' })]);

let seed = 20261210;
function rnd() { seed |= 0; seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }
const pick = (a) => a[Math.floor(rnd() * a.length)];
for (let n = 0; n < 70; n++) {
  const w = 1 + Math.floor(rnd() * 7), l = 1 + Math.floor(rnd() * 7), h = pick([1, 1, 1, 2, 2, 3]);
  const pWall = pick([0.1, 0.25, 0.4, 0.6]), outer = rnd() < 0.7, pBlack = pick([0, 0, 0.06, 0.12]);
  const floors = [];
  for (let z = 0; z < h; z++) {
    const rows = [];
    for (let y = 0; y <= 2 * l; y++) {
      let row = '';
      for (let x = 0; x <= 2 * w; x++) {
        const edge = x === 0 || y === 0 || x === 2 * w || y === 2 * l;
        if (x % 2 === 0 && y % 2 === 0) row += '+';
        else if (x % 2 === 1 && y % 2 === 1) row += rnd() < pBlack ? 'B' : ' ';
        else row += (edge ? outer : rnd() < pWall) ? (x % 2 === 1 ? '-' : '|') : ' ';
      }
      rows.push(row);
    }
    floors.push(rows);
  }
  const elevators = {};
  if (h > 1) for (let k = 0; k < 1 + Math.floor(rnd() * 3); k++) {
    const a = Math.floor(rnd() * h); let b = Math.floor(rnd() * h); if (b === a) b = (a + 1) % h;
    const x = 1 + 2 * Math.floor(rnd() * w), y = 1 + 2 * Math.floor(rnd() * l);
    elevators[`${x},${y},${a}`] = b;
    if (rnd() < 0.7) elevators[`${x},${y},${b}`] = a;
  }
  if (rnd() < 0.9) { // the start tile, on floor 0
    const x = 1 + 2 * Math.floor(rnd() * w), y = 1 + 2 * Math.floor(rnd() * l);
    const r = floors[0][y]; floors[0][y] = r.slice(0, x) + 'S' + r.slice(x + 1);
  }
  cases.push({ name: `random ${n}`, floors, elevators });
}

function parse(floors, elevators) {
  const cells = {}; let startTile = { x: 0, y: 0, z: 0 };
  const width = (floors[0][0].length - 1) / 2, length = (floors[0].length - 1) / 2;
  floors.forEach((rows, z) => {
    for (let y = 0; y < rows.length; y++) for (let x = 0; x < rows[y].length; x++) {
      const ch = rows[y][x];
      if (ch === '-' || ch === '|') cells[`${x},${y},${z}`] = { isWall: true };
    }
    for (let y = 1; y < 2 * length; y += 2) for (let x = 1; x < 2 * width; x += 2) {
      const ch = rows[y][x];
      cells[`${x},${y},${z}`] = { isTile: true, tile: { black: ch === 'B', changeFloorTo: elevators[`${x},${y},${z}`] ?? z } };
      if (ch === 'S') startTile = { x, y, z };
    }
  });
  return { cells, startTile, width, length, height: floors.length };
}
for (const c of cases) {
  const s = parse(c.floors, c.elevators); MazeLinear.recalculate(s);
  const rows = (f) => c.floors.map((_, z) => { const out = []; for (let y = 1; y < 2 * s.length; y += 2) { let r = ''; for (let x = 1; x < 2 * s.width; x += 2) r += f(s.cells[`${x},${y},${z}`]); out.push(r); } return out; });
  c.linear = rows((cell) => (cell.isLinear ? 'L' : '.'));
  c.reachable = rows((cell) => (cell.tile.reachable ? 'R' : '.'));
}
const source = { repo: 'robocup-junior/rcj-rescue-cms', path: 'public/javascripts/admin/mapEditor/mazeLinear.js', commit: 'b36fd4ad55fa148734f1c5bb7ad2c79ca8cad66c', how: 'linear and reachable are what that file computes (run with node) for each map; random cases come from a seeded generator; scripts/gen_maze_linear_fixtures.js makes this file' };
fs.writeFileSync(outFile, '{\n "source": ' + JSON.stringify(source) + ',\n "cases": [\n' + cases.map((c) => '  ' + JSON.stringify(c)).join(',\n') + '\n ]\n}\n');
console.log(cases.length, 'cases written to', outFile);
