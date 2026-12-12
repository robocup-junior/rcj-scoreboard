/**
 * What the Maze builder shows from the walls: which tiles are linear or floating, which cannot be
 * reached from the start tile, and the counts line. The answer comes from rescue_maze_linear.js (the
 * same algorithm the server runs, rescue/maps/maze_linear.py), worked out on a lattice built from the
 * map document, so the document itself is never touched.
 *
 * Only for rule sets that use it: `enabled(types)` is true when an element type declares a
 * `computed:tile_kind` attribute. A tile whose element type has the `virtual_wall` flag (Black tile,
 * the Start tile of the standard set) counts as walled on all four sides.
 *
 * Browser: window.RCJMazeOverlay.
 */
(function () {
  "use strict";

  const SOURCE = "computed:tile_kind";

  function enabled(types) {
    return Object.values(types).some((t) => (t.attributes || []).some((a) => a.source === SOURCE));
  }

  function walled(type) {
    return !!(type && type.flags && type.flags.virtual_wall);
  }

  // The CMS-shaped lattice of a document (tiles at odd places, walls between, the border all round).
  function lattice(doc, types) {
    const { width, length, floors } = doc.size;
    const stairs = {};
    doc.tiles.forEach((t) => { stairs[t.x + "," + t.y + "," + t.z] = t.stairs_to; });
    const black = new Set();
    doc.elements.forEach((e) => {
      if (!e.edge && walled(types[e.type])) black.add(e.tile.join(","));
    });
    const cells = {};
    for (let z = 0; z < floors; z += 1) {
      for (let y = 0; y < length; y += 1) {
        for (let x = 0; x < width; x += 1) {
          const at = x + "," + y + "," + z;
          cells[2 * x + 1 + "," + (2 * y + 1) + "," + z] = {
            isTile: true,
            tile: { black: black.has(at), changeFloorTo: stairs[at] !== undefined ? stairs[at] : z },
          };
        }
      }
      for (let x = 0; x < width; x += 1) {
        cells[2 * x + 1 + ",0," + z] = { isWall: true };
        cells[2 * x + 1 + "," + 2 * length + "," + z] = { isWall: true };
      }
      for (let y = 0; y < length; y += 1) {
        cells["0," + (2 * y + 1) + "," + z] = { isWall: true };
        cells[2 * width + "," + (2 * y + 1) + "," + z] = { isWall: true };
      }
    }
    doc.walls.forEach((w) => {
      cells[w.side === "north" ? 2 * w.x + 1 + "," + 2 * w.y + "," + w.z : 2 * w.x + "," + (2 * w.y + 1) + "," + w.z] = { isWall: true };
    });
    return cells;
  }

  function analyse(doc, types) {
    const out = {
      enabled: enabled(types),
      hasStart: !!doc.start,
      linear: new Set(),
      reachable: new Set(),
      counts: { linear: 0, floating: 0, black: 0, unreachable: 0 },
    };
    if (!out.enabled) return out;
    const { width, length, floors } = doc.size;
    let worked = null;
    if (doc.start) {
      const start = types.start;
      worked = {
        cells: lattice(doc, types),
        startTile: { x: 2 * doc.start.x + 1, y: 2 * doc.start.y + 1, z: doc.start.z },
        startWalled: start ? walled(start) : true,
        width, length, height: floors,
      };
      window.MazeLinear.recalculate(worked);
    }
    const black = new Set();
    doc.elements.forEach((e) => { if (!e.edge && walled(types[e.type])) black.add(e.tile.join(",")); });
    for (let z = 0; z < floors; z += 1) {
      for (let y = 0; y < length; y += 1) {
        for (let x = 0; x < width; x += 1) {
          const own = x + "," + y + "," + z;
          const isBlack = black.has(own);
          if (isBlack) out.counts.black += 1;
          if (!worked) continue;
          const done = worked.cells[2 * x + 1 + "," + (2 * y + 1) + "," + z];
          const reachable = !!(done && done.tile && done.tile.reachable);
          const linear = !!(done && done.isLinear);
          if (reachable) out.reachable.add(own);
          if (linear) out.linear.add(own);
          if (isBlack) continue;
          if (!reachable) out.counts.unreachable += 1;
          else if (linear) out.counts.linear += 1;
          else out.counts.floating += 1;
        }
      }
    }
    return out;
  }

  // "18 linear · 9 floating · 1 black · 2 unreachable", or why there is nothing to count yet.
  function summary(analysis) {
    if (!analysis.hasStart) return "No start tile: linear and floating tiles can't be worked out yet.";
    const c = analysis.counts;
    const parts = [c.linear + " linear", c.floating + " floating", c.black + " black"];
    if (c.unreachable) parts.push(c.unreachable + " unreachable");
    return parts.join(" · ");
  }

  window.RCJMazeOverlay = { analyse, summary, enabled };
})();
