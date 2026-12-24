/*
 * Region select: what lies in a block of tiles on one floor, and moving, copying, cutting, pasting,
 * duplicating, nudging and clearing it. The block's contents are its elements, the walls on and
 * round its edges, and (Line) its tiles; the start tile moves with a block but is never copied.
 * Edits are plain functions of the document; the editor wraps each in one undo step.
 *
 * Browser: window.RCJEditor.selection.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const PlacementError = D.PlacementError;

  function rectOf(sel) {
    return { z: sel.z, x0: Math.min(sel.x0, sel.x1), y0: Math.min(sel.y0, sel.y1), x1: Math.max(sel.x0, sel.x1), y1: Math.max(sel.y0, sel.y1) };
  }

  const within = (r, x, y) => x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1;

  function wallInside(r, w) {
    if (w.z !== r.z) return false;
    const beside = w.side === "north" ? [w.x, w.y - 1] : [w.x - 1, w.y];
    return within(r, w.x, w.y) || within(r, beside[0], beside[1]);
  }

  // What lies in the block, positions relative to its top left tile.
  function collect(doc, r) {
    const out = { w: r.x1 - r.x0 + 1, h: r.y1 - r.y0 + 1, elements: [], walls: [], tiles: [], designs: {}, start: null };
    doc.elements.forEach((e) => {
      if (e.tile[2] === r.z && within(r, e.tile[0], e.tile[1])) {
        const c = D.clone(e);
        c.tile = [e.tile[0] - r.x0, e.tile[1] - r.y0];
        out.elements.push(c);
      }
    });
    doc.walls.forEach((w) => {
      if (wallInside(r, w)) out.walls.push({ dx: w.x - r.x0, dy: w.y - r.y0, side: w.side });
    });
    (doc.tiles || []).forEach((t) => {
      if (t.z === r.z && within(r, t.x, t.y)) {
        out.tiles.push({ dx: t.x - r.x0, dy: t.y - r.y0, design: t.design, rotation: t.rotation, mirror: t.mirror });
        out.designs[t.design] = D.clone(doc.tile_set.designs[t.design]);
      }
    });
    if (doc.start && doc.start.z === r.z && within(r, doc.start.x, doc.start.y)) out.start = [doc.start.x - r.x0, doc.start.y - r.y0];
    return out;
  }

  // The types whose element is the start of a Maze map (a Line map has `doc.start`).
  function startTypes(doc) {
    return new Set(doc.types.filter((t) => t.role === "start").map((t) => t.id));
  }

  // Take everything in the block off the document (the start tile too, unless `keepStart`).
  function clearBlock(doc, r, keepStart) {
    const starts = startTypes(doc);
    doc.elements = doc.elements.filter((e) => !(e.tile[2] === r.z && within(r, e.tile[0], e.tile[1])) || (keepStart && starts.has(e.type)));
    doc.walls = doc.walls.filter((w) => !wallInside(r, w));
    if (doc.tiles) doc.tiles = doc.tiles.filter((t) => !(t.z === r.z && within(r, t.x, t.y)));
    if (!keepStart && doc.start && doc.start.z === r.z && within(r, doc.start.x, doc.start.y)) doc.start = null;
    if (doc.league === "line") E.line.pruneDesigns(doc);
  }

  function reid(doc, element) {
    const k = D.whereKey(D.typesOf(doc)[element.type] || {});
    if (doc.league === "line") {
      const base = element.type + "@" + element.tile.join(",") + "#";
      const used = doc.elements.filter((e) => e.id.startsWith(base) && /^\d+$/.test(e.id.slice(base.length))).map((e) => Number(e.id.slice(base.length)));
      element.id = base + (used.length ? Math.max(...used) + 1 : 0);
    } else {
      element.id = D.elementId(doc, element.type, element.tile, k ? element[k] : null);
    }
  }

  // Put a collected block down with its top left tile at (px, py) on floor z. What was in the way is
  // taken off first. A tile that falls off the map, or into a hole, refuses the whole paste. A floor
  // change that would lead to its own floor, or to a floor the map lacks, is left out.
  function put(doc, clip, px, py, z, withStart) {
    const rect = { z, x0: px, y0: py, x1: px + clip.w - 1, y1: py + clip.h - 1 };
    const spots = [];
    const starts = startTypes(doc);
    const elements = clip.elements.filter((e) => (e.type === D.FLOOR_CHANGE
      ? e.attrs.to !== z && e.attrs.to < doc.size.floors
      : withStart || !starts.has(e.type)));
    elements.forEach((e) => spots.push(e.tile));
    clip.tiles.forEach((t) => spots.push([t.dx, t.dy]));
    spots.forEach(([dx, dy]) => {
      if (!D.inside(doc, px + dx, py + dy, z)) {
        throw new PlacementError(D.isHole(doc, px + dx, py + dy) ? "That would put part of it on a tile that is taken out of the map." : "That would put part of it off the map.");
      }
    });
    const edges = clip.walls.map((w) => ({ x: px + w.dx, y: py + w.dy, z, side: w.side }));
    clearBlock(doc, rect, true);
    Object.keys(clip.designs).forEach((k) => { doc.tile_set.designs[k] = D.clone(clip.designs[k]); });
    clip.tiles.forEach((t) => doc.tiles.push({ x: px + t.dx, y: py + t.dy, z, design: t.design, rotation: t.rotation, mirror: t.mirror }));
    if (doc.tiles) doc.tiles.sort((a, b) => a.z - b.z || a.y - b.y || a.x - b.x);
    elements.forEach((e) => {
      const c = D.clone(e);
      c.tile = [px + e.tile[0], py + e.tile[1], z];
      doc.elements.push(c);
      reid(doc, c);
    });
    edges.forEach((w) => {
      const beside = w.side === "north" ? [w.x, w.y - 1] : [w.x - 1, w.y];
      if (!D.inside(doc, w.x, w.y, z) || !D.inside(doc, beside[0], beside[1], z) || D.wallIndex(doc, w.x, w.y, z, w.side) >= 0) return;
      doc.walls.push(w);
    });
    D.sortWalls(doc);
    if (withStart && clip.start) doc.start = { x: px + clip.start[0], y: py + clip.start[1], z };
    if (doc.league === "line") E.line.pruneDesigns(doc);
    return rect;
  }

  // Move the block by (dx, dy) tiles; the block's rectangle after the move.
  function move(doc, r, dx, dy) {
    const clip = collect(doc, r);
    clearBlock(doc, r, false);
    const nx = r.x0 + dx;
    const ny = r.y0 + dy;
    if (nx < 0 || ny < 0 || nx + clip.w > doc.size.width || ny + clip.h > doc.size.length) throw new PlacementError("That would move part of it off the map.");
    put(doc, clip, nx, ny, r.z, true);
    return { z: r.z, x0: nx, y0: ny, x1: nx + clip.w - 1, y1: ny + clip.h - 1 };
  }

  // Take the elements, walls and tiles off (the start tile stays); what a Delete does.
  function wipe(doc, r) {
    clearBlock(doc, r, true);
  }

  E.selection = { rectOf, within, collect, put, move, wipe, clearBlock, reid };
})(this);
