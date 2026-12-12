/*
 * Selecting a block of tiles on one floor of a Maze document and moving, copying, pasting,
 * rotating and deleting it. Pure functions on a document (rescue_map_model.js); no DOM.
 *
 * A block is a rectangle of tiles {x0, y0, x1, y1, z} (x0 <= x1, y0 <= y1). What belongs to it: the
 * elements on its tiles, their floor changes and every wall on an edge of one of its tiles (the
 * outer wall is not a wall that can be copied). The start tile never moves or goes: there is one.
 * A copy ("clip") keeps places relative to the block's north-west tile, so it can be rotated and
 * pasted anywhere.
 *
 * Browser: window.RCJMapSelection. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(require("./rescue_map_model.js"));
  else root.RCJMapSelection = factory(root.RCJMapModel);
})(this, function (Model) {
  "use strict";

  const CLOCKWISE = { north: "east", east: "south", south: "west", west: "north" };

  function rect(a, b) {
    return { x0: Math.min(a[0], b[0]), y0: Math.min(a[1], b[1]), x1: Math.max(a[0], b[0]), y1: Math.max(a[1], b[1]), z: a[2] };
  }

  function contains(r, tile) {
    return !!r && tile[2] === r.z && tile[0] >= r.x0 && tile[0] <= r.x1 && tile[1] >= r.y0 && tile[1] <= r.y1;
  }

  function tilesOf(r) {
    const out = [];
    for (let y = r.y0; y <= r.y1; y += 1) for (let x = r.x0; x <= r.x1; x += 1) out.push([x, y, r.z]);
    return out;
  }

  // The block's contents as a clip.
  function extract(doc, r) {
    const clip = { w: r.x1 - r.x0 + 1, h: r.y1 - r.y0 + 1, elements: [], walls: [], stairs: [] };
    const seen = new Set();
    tilesOf(r).forEach((tile) => {
      const dx = tile[0] - r.x0;
      const dy = tile[1] - r.y0;
      Model.elementsOn(doc, tile).forEach((e) => {
        clip.elements.push({ type: e.type, dx, dy, edge: e.edge || null, attrs: JSON.parse(JSON.stringify(e.attrs || {})) });
      });
      const to = Model.stairsOf(doc, tile);
      if (to !== null) clip.stairs.push({ dx, dy, to });
      Model.SIDES.forEach((side) => {
        if (Model.isBorder(doc, tile[0], tile[1], tile[2], side) || !Model.hasWall(doc, tile[0], tile[1], tile[2], side)) return;
        const [wx, wy, , ws] = Model.canonicalEdge(tile[0], tile[1], tile[2], side);
        const id = wx + "," + wy + "," + ws;
        if (seen.has(id)) return;
        seen.add(id);
        clip.walls.push({ dx, dy, side });
      });
    });
    return clip;
  }

  // Take everything of the block away: its elements, floor changes and the walls on its tiles' edges.
  function clear(doc, r) {
    tilesOf(r).forEach((tile) => {
      doc.elements = doc.elements.filter((e) => !(e.tile[0] === tile[0] && e.tile[1] === tile[1] && e.tile[2] === tile[2]));
      doc.tiles = doc.tiles.filter((t) => !(t.x === tile[0] && t.y === tile[1] && t.z === tile[2]));
      Model.SIDES.forEach((side) => {
        if (!Model.isBorder(doc, tile[0], tile[1], tile[2], side)) Model.setWall(doc, tile, side, false);
      });
    });
  }

  // Put a clip down with its north-west tile at (x, y) on floor z, replacing what is in the way.
  // What falls outside the map is dropped; returns how many placements were dropped.
  function paste(doc, types, clip, x, y, z) {
    const target = { x0: x, y0: y, x1: Math.min(x + clip.w - 1, doc.size.width - 1), y1: Math.min(y + clip.h - 1, doc.size.length - 1), z };
    let dropped = 0;
    if (!Model.inside(doc, x, y, z)) return clip.elements.length;
    clear(doc, target);
    clip.walls.forEach((w) => {
      const tile = [x + w.dx, y + w.dy, z];
      if (Model.inside(doc, tile[0], tile[1], tile[2]) && !Model.isBorder(doc, tile[0], tile[1], tile[2], w.side)) Model.setWall(doc, tile, w.side, true);
    });
    clip.stairs.forEach((s) => {
      const tile = [x + s.dx, y + s.dy, z];
      if (Model.inside(doc, tile[0], tile[1], tile[2]) && s.to < doc.size.floors) Model.setStairs(doc, tile, s.to);
    });
    clip.elements.forEach((e) => {
      const tile = [x + e.dx, y + e.dy, z];
      const type = types[e.type];
      const stays = Model.inside(doc, tile[0], tile[1], tile[2]) && !(type && Model.flag(type, "no_entry") && Model.isStart(doc, tile));
      if (!stays) { dropped += 1; return; }
      const id = Model.elementId(doc, e.type, tile, e.edge);
      const copy = { id, type: e.type, tile };
      if (e.edge) copy.edge = e.edge;
      copy.attrs = JSON.parse(JSON.stringify(e.attrs));
      doc.elements.push(copy);
    });
    return dropped;
  }

  // A clip turned a quarter clockwise.
  function rotate(clip) {
    const turn = (dx, dy) => [clip.h - 1 - dy, dx];
    return {
      w: clip.h,
      h: clip.w,
      elements: clip.elements.map((e) => {
        const [dx, dy] = turn(e.dx, e.dy);
        return { type: e.type, dx, dy, edge: e.edge ? CLOCKWISE[e.edge] : null, attrs: e.attrs };
      }),
      walls: clip.walls.map((w) => {
        const [dx, dy] = turn(w.dx, w.dy);
        return { dx, dy, side: CLOCKWISE[w.side] };
      }),
      stairs: clip.stairs.map((s) => {
        const [dx, dy] = turn(s.dx, s.dy);
        return { dx, dy, to: s.to };
      }),
    };
  }

  return { rect, contains, tilesOf, extract, clear, paste, rotate };
});
