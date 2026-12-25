/*
 * What the Maze editor shows from the walls: which tiles are linear or floating, which cannot be
 * reached from the start tile, the counts line, and why a tile floats.
 *
 * The rule is the one the server scores with (rescue/maps/maze_linear.py): a tile is linear when a
 * wall next to it is joined, wall to wall, to the walls around the start tile. A tile with the "Robot
 * may not enter" effect of its element type counts as walled on all four sides, never by the type's
 * name; the start tile always does. A floor change lets a chain of walls continue on the other floor.
 *
 * It is worked out on a lattice: tiles at odd x and y, a wall at one odd and one even coordinate, all
 * as "x,y,z" keys. rescue/tests/fixtures/maze_linear.json and maze_analysis.json hold the answers
 * that this file and the Python must both give.
 *
 * The algorithm is that of the Rescue CMS (https://github.com/robocup-junior/rcj-rescue-cms,
 * public/javascripts/admin/mapEditor/mazeLinear.js), under its MIT licence:
 *
 *   The MIT License (MIT)
 *
 *   Copyright (c) 2016 Fredrik Lofgren
 *
 *   Permission is hereby granted, free of charge, to any person obtaining a copy of this software
 *   and associated documentation files (the "Software"), to deal in the Software without
 *   restriction, including without limitation the rights to use, copy, modify, merge, publish,
 *   distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
 *   Software is furnished to do so, subject to the following conditions:
 *
 *   The above copyright notice and this permission notice shall be included in all copies or
 *   substantial portions of the Software.
 *
 *   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
 *   BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
 *   NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
 *   DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 *   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
 *
 * Browser: window.RCJMazeOverlay.
 */
(function (root) {
  "use strict";

  const D = root.RCJEditor.doc;
  const NEIGHBOURS = [[0, -1], [1, 0], [-1, 0], [0, 1]];
  // The walls joined to a wall of each direction (offsets from its lattice place).
  const HORIZONTAL_NEXT = [[2, 0], [-2, 0], [-1, -1], [-1, 1], [1, -1], [1, 1]];
  const VERTICAL_NEXT = [[0, -2], [0, 2], [-1, -1], [-1, 1], [1, -1], [1, 1]];

  const at = (x, y, z) => x + "," + y + "," + z;
  const placeOf = (k) => k.split(",").map(Number);
  // The lattice place of a tile of the document, and of a wall on one of its edges.
  const tileAt = (x, y, z) => at(2 * x + 1, 2 * y + 1, z);
  const wallAt = (w) => (w.side === "north" ? at(2 * w.x + 1, 2 * w.y, w.z) : at(2 * w.x, 2 * w.y + 1, w.z));

  function onFloor(k, z) {
    const [x, y] = placeOf(k);
    return at(x, y, z);
  }

  // The four edges of the tile at `k`.
  function sides(k) {
    const [x, y, z] = placeOf(k);
    return NEIGHBOURS.map(([dx, dy]) => at(x + dx, y + dy, z));
  }

  // The edge a wall's lattice place stands for: {x, y, z, side}.
  function edgeOf(k) {
    const [x, y, z] = placeOf(k);
    return x % 2 === 1 ? { x: (x - 1) / 2, y: y / 2, z, side: "north" } : { x: x / 2, y: (y - 1) / 2, z, side: "west" };
  }

  // The walls joined to the wall at `k`, as if it stood on floor `z`.
  function joinedTo(k, z) {
    const [x, y] = placeOf(k);
    return (x % 2 === 1 ? HORIZONTAL_NEXT : VERTICAL_NEXT).map(([dx, dy]) => at(x + dx, y + dy, z));
  }

  // The twelve walls that make the tile at `k` linear: its own four and those in line with them.
  function wallsNear(k) {
    const [x, y, z] = placeOf(k);
    return [-2, 0, 2].flatMap((d) => [at(x + d, y - 1, z), at(x + d, y + 1, z), at(x - 1, y + d, z), at(x + 1, y + d, z)]);
  }

  // Every place that `next(place)` leads to from the places `from`.
  function flood(from, next) {
    const seen = new Set(from);
    const stack = Array.from(seen);
    while (stack.length) {
      next(stack.pop()).forEach((k) => {
        if (seen.has(k)) return;
        seen.add(k);
        stack.push(k);
      });
    }
    return seen;
  }

  // The lattice of a document: its walls, the border all round and along every hole among them, and
  // its tiles (none in a hole), each with `walled` and the `floor` it leads to.
  function lattice(doc) {
    const { width, length, floors } = doc.size;
    const types = D.typesOf(doc);
    const links = D.floorLinks(doc);
    const holes = D.holeSet(doc);
    const walled = new Set(doc.elements.filter((e) => D.effect(types[e.type], "no_entry")).map((e) => e.tile.join(",")));
    const inGrid = (x, y) => x >= 0 && x < width && y >= 0 && y < length;
    const isHole = (x, y) => holes.has(x + "," + y);
    const walls = new Set(doc.walls.map(wallAt));
    const tiles = new Map();
    for (let z = 0; z < floors; z += 1) {
      for (let y = 0; y < length; y += 1) {
        for (let x = 0; x < width; x += 1) {
          NEIGHBOURS.forEach(([dx, dy]) => {
            const beside = [x + dx, y + dy];
            if (!inGrid(...beside) || isHole(...beside) !== isHole(x, y)) walls.add(at(2 * x + 1 + dx, 2 * y + 1 + dy, z));
          });
          if (isHole(x, y)) continue;
          const own = at(x, y, z);
          tiles.set(tileAt(x, y, z), { own, walled: walled.has(own), floor: links.has(own) ? links.get(own) : z });
        }
      }
    }
    // A map has one start; with several the first one counts.
    const start = D.roleTiles(doc, "start")[0];
    return { width, length, walls, tiles, start: start && tileAt(...start) };
  }

  /**
   * Work out a lattice {width, length, walls: Set, tiles: Map (floor by floor, row by row), start}:
   * the `joined` walls (those in a chain from the start tile), and the `linear` and `reachable`
   * tiles. Without a start tile all three are empty.
   */
  function solve({ width, length, walls, tiles, start }) {
    const from = start ? [start] : [];
    const virtual = new Set(from.flatMap(sides));
    // The edges of a tile that changes floor: the floor the wall goes on to, or null when it does not
    // stand on both floors and so joins nothing.
    const shaft = new Map();
    tiles.forEach((tile, k) => {
      sides(k).forEach((edge) => {
        if (tile.walled) virtual.add(edge);
        if (tile.floor === placeOf(k)[2]) return;
        shaft.set(edge, walls.has(edge) && walls.has(onFloor(edge, tile.floor)) ? tile.floor : null);
      });
    });

    const solid = (k) => (walls.has(k) || virtual.has(k)) && shaft.get(k) !== null;
    // The floors a joined wall passes the chain on to.
    const floorsOf = (k) => (shaft.has(k) ? [placeOf(k)[2], shaft.get(k)] : [placeOf(k)[2]]);
    const joined = flood(from.flatMap(wallsNear).filter(solid), (k) => floorsOf(k).flatMap((z) => joinedTo(k, z)).filter(solid));

    const touched = new Set(Array.from(joined).flatMap((k) => floorsOf(k).map((z) => onFloor(k, z))));
    const linear = new Set(Array.from(tiles.keys()).filter((k) => wallsNear(k).some((w) => touched.has(w))));

    // An open outer edge leads out of the maze, and a robot may go round it on the right and below.
    const reachable = flood(from, (k) => {
      const [x, y, z] = placeOf(k);
      const next = NEIGHBOURS
        .filter(([dx, dy]) => !walls.has(at(x + dx, y + dy, z)))
        .map(([dx, dy]) => [x + 2 * dx, y + 2 * dy, z]);
      if (tiles.has(k)) next.push([x, y, tiles.get(k).floor]);
      return next.filter(([nx, ny]) => nx > 0 && nx <= 2 * width + 1 && ny > 0 && ny <= 2 * length + 1).map((p) => at(...p));
    });
    return { joined, linear, reachable };
  }

  function analyse(doc) {
    const maze = lattice(doc);
    const found = solve(maze);
    const out = {
      hasStart: !!maze.start, linear: new Set(), reachable: new Set(), black: new Set(), walls: maze.walls, joined: found.joined,
      counts: { linear: 0, floating: 0, black: 0, unreachable: 0 },
    };
    maze.tiles.forEach((tile, k) => {
      const linear = found.linear.has(k);
      const reachable = found.reachable.has(k);
      if (tile.walled) out.black.add(tile.own);
      if (linear) out.linear.add(tile.own);
      if (reachable) out.reachable.add(tile.own);
      out.counts[tile.walled ? "black" : !reachable ? "unreachable" : linear ? "linear" : "floating"] += 1;
    });
    return out;
  }

  // "18 linear · 9 floating · 1 black · 2 unreachable", or why there is nothing to count yet.
  function summary(a) {
    if (!a.hasStart) return "No start tile: linear and floating tiles can't be worked out yet.";
    const c = a.counts;
    const parts = [c.linear + " linear", c.floating + " floating", c.black + " black"];
    if (c.unreachable) parts.push(c.unreachable + " unreachable");
    return parts.join(" · ");
  }

  // Why the tile is what it is: {kind, text, walls: [edge]} (the walls to highlight, as edges).
  function why(a, tile) {
    const own = at(...tile);
    if (!a.hasStart) return { kind: "nostart", text: "There is no start tile yet, so linear and floating tiles can't be worked out.", walls: [] };
    if (a.black.has(own)) return { kind: "black", text: "Robots may not enter this tile: it counts as walled on all four sides, so its walls are part of a chain.", walls: [] };
    if (!a.reachable.has(own)) return { kind: "unreachable", text: "A robot cannot reach this tile from the start: walls close it off.", walls: [] };
    if (a.linear.has(own)) return { kind: "linear", text: "Linear: a wall next to it is joined, wall to wall, to the outer wall.", walls: [] };
    const loose = wallsNear(tileAt(...tile)).filter((k) => a.walls.has(k) && !a.joined.has(k));
    if (!loose.length) {
      return { kind: "floating", text: "Floating: no wall touches it or stands next to it, so nothing joins it to the outer wall.", walls: [] };
    }
    const chain = flood(loose, (k) => joinedTo(k, placeOf(k)[2]).filter((n) => a.walls.has(n) && !a.joined.has(n)));
    const walls = Array.from(chain, edgeOf);
    return {
      kind: "floating",
      text: "Floating: " + (walls.length === 1 ? "the wall" : "the " + walls.length + " walls") + " next to it " + (walls.length === 1 ? "is" : "make a chain that is") +
        " not joined to the outer wall. Close the gap, or join it to a wall that is, and the tile turns linear. The chain is marked on the map.",
      walls,
    };
  }

  // The drawn walls that belong to a chain not joined to the outer wall.
  const floatingWalls = (a, doc) => doc.walls.filter((w) => !a.joined.has(wallAt(w)));

  root.RCJMazeOverlay = { analyse, summary, why, floatingWalls, solve };
})(this);
