/**
 * What the Maze editor shows from the walls: which tiles are linear or floating, which cannot be
 * reached from the start tile, the counts line, and why a tile floats. The answer comes from
 * rescue_maze_linear.js (the same algorithm the server runs, rescue/maps/maze_linear.py), worked out
 * on a lattice built from the map document exactly as `_Maze.add_format` builds it, so the document
 * itself is never touched. Proven on rescue/tests/fixtures/maze_analysis.json (the Python's answers).
 *
 * Which tiles count as walled on all four sides is the "Robot may not enter" effect of the element
 * types the map embeds, never a type's name; the start tile always does (the CMS rule). A floor change
 * lets a wall chain continue on the other floor.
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

  // The CMS-shaped lattice of a document: tiles at odd places (none in a hole), walls between them,
  // the border all round and along every hole.
  function lattice(doc) {
    const { width, length, floors } = doc.size;
    const types = D.typesOf(doc);
    const links = D.floorLinks(doc);
    const holes = D.holeSet(doc);
    const walled = new Set();
    doc.elements.forEach((e) => { if (D.effect(types[e.type], "no_entry")) walled.add(e.tile.join(",")); });
    const first = D.roleTiles(doc, "start")[0]; // a map has one start; with several the first one counts
    const cells = {};
    for (let z = 0; z < floors; z += 1) {
      for (let y = 0; y < length; y += 1) {
        for (let x = 0; x < width; x += 1) {
          if (holes.has(x + "," + y)) continue;
          const own = at(x, y, z);
          cells[at(2 * x + 1, 2 * y + 1, z)] = { isTile: true, tile: { black: walled.has(own), start: !!first && first.join() === own, changeFloorTo: links.has(own) ? links.get(own) : z } };
        }
      }
      for (let x = 0; x < width; x += 1) {
        cells[at(2 * x + 1, 0, z)] = { isWall: true };
        cells[at(2 * x + 1, 2 * length, z)] = { isWall: true };
      }
      for (let y = 0; y < length; y += 1) {
        cells[at(0, 2 * y + 1, z)] = { isWall: true };
        cells[at(2 * width, 2 * y + 1, z)] = { isWall: true };
      }
      doc.holes.forEach(([hx, hy]) => {
        NEIGHBOURS.forEach(([dx, dy]) => {
          const nx = hx + dx;
          const ny = hy + dy;
          if (nx >= 0 && nx < width && ny >= 0 && ny < length && !holes.has(nx + "," + ny)) cells[at(2 * hx + 1 + dx, 2 * hy + 1 + dy, z)] = { isWall: true };
        });
      });
    }
    doc.walls.forEach((w) => {
      cells[w.side === "north" ? at(2 * w.x + 1, 2 * w.y, w.z) : at(2 * w.x, 2 * w.y + 1, w.z)] = { isWall: true };
    });
    return cells;
  }

  // The connected walls (lattice places "x,y,z") of `cells` that start at `from`, among those `keep` says yes to.
  function chain(cells, from, keep) {
    const seen = new Set([from]);
    const stack = [from];
    while (stack.length) {
      const [x, y, z] = stack.pop().split(",").map(Number);
      const next = x % 2 === 1 ? HORIZONTAL_NEXT : VERTICAL_NEXT;
      next.forEach(([dx, dy]) => {
        const k = at(x + dx, y + dy, z);
        if (!seen.has(k) && cells[k] && cells[k].isWall && keep(cells[k])) {
          seen.add(k);
          stack.push(k);
        }
      });
    }
    return Array.from(seen);
  }

  // The edge a wall's lattice place stands for: {x, y, z, side}.
  function edgeOf(k) {
    const [x, y, z] = k.split(",").map(Number);
    return x % 2 === 1 ? { x: (x - 1) / 2, y: y / 2, z, side: "north" } : { x: x / 2, y: (y - 1) / 2, z, side: "west" };
  }

  function analyse(doc) {
    const { width, length, floors } = doc.size;
    const out = {
      hasStart: D.roleTiles(doc, "start").length > 0, linear: new Set(), reachable: new Set(), black: new Set(), cells: null,
      counts: { linear: 0, floating: 0, black: 0, unreachable: 0 },
    };
    const types = D.typesOf(doc);
    doc.elements.forEach((e) => { if (D.effect(types[e.type], "no_entry")) out.black.add(e.tile.join(",")); });
    out.counts.black = out.black.size;
    if (!out.hasStart) return out;
    const worked = { cells: lattice(doc), startWalled: true, width, length, height: floors };
    root.MazeLinear.recalculate(worked);
    out.cells = worked.cells;
    const holes = D.holeSet(doc);
    for (let z = 0; z < floors; z += 1) {
      for (let y = 0; y < length; y += 1) {
        for (let x = 0; x < width; x += 1) {
          if (holes.has(x + "," + y)) continue;
          const own = at(x, y, z);
          const cell = worked.cells[at(2 * x + 1, 2 * y + 1, z)];
          const reachable = !!(cell && cell.tile && cell.tile.reachable);
          const linear = !!(cell && cell.isLinear);
          if (reachable) out.reachable.add(own);
          if (linear) out.linear.add(own);
          if (out.black.has(own)) continue;
          if (!reachable) out.counts.unreachable += 1;
          else if (linear) out.counts.linear += 1;
          else out.counts.floating += 1;
        }
      }
    }
    return out;
  }

  // "18 linear · 9 floating · 1 black · 2 unreachable", or why there is nothing to count yet.
  function summary(a) {
    if (!a.hasStart) return gettext("No start tile: linear and floating tiles can't be worked out yet.");
    const c = a.counts;
    const text = c.unreachable
      ? gettext("%(linear)s linear · %(floating)s floating · %(black)s black · %(unreachable)s unreachable")
      : gettext("%(linear)s linear · %(floating)s floating · %(black)s black");
    return interpolate(text, c, true);
  }

  // The walls next to a tile that could make it linear, as lattice places.
  function nearWalls(x, y, z) {
    const tx = 2 * x + 1;
    const ty = 2 * y + 1;
    const out = [];
    [-2, 0, 2].forEach((d) => {
      out.push(at(tx + d, ty - 1, z), at(tx + d, ty + 1, z), at(tx - 1, ty + d, z), at(tx + 1, ty + d, z));
    });
    return out;
  }

  // Why the tile is what it is: {kind, text, walls: [edge]} (the walls to highlight, as edges).
  function why(a, doc, tile) {
    const [x, y, z] = tile;
    const own = at(x, y, z);
    if (!a.hasStart) return { kind: "nostart", text: gettext("There is no start tile yet, so linear and floating tiles can't be worked out."), walls: [] };
    if (a.black.has(own)) return { kind: "black", text: gettext("Robots may not enter this tile: it counts as walled on all four sides, so its walls are part of a chain."), walls: [] };
    if (!a.reachable.has(own)) return { kind: "unreachable", text: gettext("A robot cannot reach this tile from the start: walls close it off."), walls: [] };
    if (a.linear.has(own)) return { kind: "linear", text: gettext("Linear: a wall next to it is joined, wall to wall, to the outer wall."), walls: [] };
    const loose = nearWalls(x, y, z).filter((k) => a.cells[k] && a.cells[k].isWall && !a.cells[k].isLinear);
    if (!loose.length) {
      return { kind: "floating", text: gettext("Floating: no wall touches it or stands next to it, so nothing joins it to the outer wall."), walls: [] };
    }
    const found = new Set();
    loose.forEach((k) => chain(a.cells, k, (c) => !c.isLinear).forEach((c) => found.add(c)));
    const walls = Array.from(found).map(edgeOf);
    return {
      kind: "floating",
      text: interpolate(
        ngettext(
          "Floating: the wall next to it is not joined to the outer wall. Close the gap, or join it to a wall that is, and the tile turns linear. The chain is marked on the map.",
          "Floating: the %(count)s walls next to it make a chain that is not joined to the outer wall. Close the gap, or join it to a wall that is, and the tile turns linear. The chain is marked on the map.",
          walls.length
        ),
        { count: walls.length },
        true
      ),
      walls,
    };
  }

  // The drawn walls that belong to a chain not joined to the outer wall.
  function floatingWalls(a, doc) {
    if (!a.cells) return [];
    return doc.walls.filter((w) => {
      const cell = a.cells[w.side === "north" ? at(2 * w.x + 1, 2 * w.y, w.z) : at(2 * w.x, 2 * w.y + 1, w.z)];
      return cell && !cell.isLinear;
    });
  }

  root.RCJMazeOverlay = { analyse, summary, why, floatingWalls, lattice };
})(this);
