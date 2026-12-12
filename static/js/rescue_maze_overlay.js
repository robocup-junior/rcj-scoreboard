/**
 * What the Maze map editor shows from the walls: which tiles are linear or floating, which cannot
 * be reached from the start tile, and the counts line. The answer comes from rescue_maze_linear.js
 * (the same algorithm the server stores as `isLinear` on save), recalculated on a copy at every
 * render, so the editor's own cells are never touched.
 *
 * Browser: window.RCJMazeOverlay.
 */
(function () {
  "use strict";

  function analyse(definition) {
    const start = definition.startTile || {};
    const hasStart = !((start.x || 0) === 0 && (start.y || 0) === 0 && (start.z || 0) === 0);
    const out = {
      hasStart,
      linear: new Set(),
      reachable: new Set(),
      counts: { linear: 0, floating: 0, black: 0, unreachable: 0 },
    };
    let worked = null;
    if (hasStart) {
      worked = {
        cells: JSON.parse(JSON.stringify(definition.cells || {})),
        startTile: start,
        width: definition.width,
        length: definition.length,
        height: definition.height,
      };
      window.MazeLinear.recalculate(worked);
    }
    for (let z = 0; z < definition.height; z += 1) {
      for (let y = 1; y < 2 * definition.length; y += 2) {
        for (let x = 1; x < 2 * definition.width; x += 2) {
          const key = x + "," + y + "," + z;
          const cell = (definition.cells || {})[key];
          const black = !!(cell && cell.tile && cell.tile.black);
          if (black) out.counts.black += 1;
          if (!hasStart) continue;
          const done = worked.cells[key];
          const reachable = !!(done && done.tile && done.tile.reachable);
          const linear = !!(done && done.isLinear);
          if (reachable) out.reachable.add(key);
          if (linear) out.linear.add(key);
          if (black) continue;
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
    return parts.join(" \u00b7 ");
  }

  window.RCJMazeOverlay = { analyse, summary };
})();
