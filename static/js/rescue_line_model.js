/*
 * Placing on a Line map document in the browser: tiles from the tile set, turning them, floor
 * changes, elements, the start and restart tiles and the evacuation zone's walls. The twin of
 * rescue/maps/line_placement.py (same sentences, same results): rescue/tests/fixtures/line_placement.json
 * holds cases both must answer the same way. No DOM.
 *
 * A palette design is what the builder offers from the tile set: { id, image, paths, attrs, zone,
 * goal?, name?, drawing? } (`id` the key the document's `tile_set.designs` keeps it under). Placing a
 * tile copies the design into the document, so a map file carries every design its tiles use.
 *
 * It is the Maze model (rescue_map_model.js) with the Line rules on top: everything the builder's
 * shared core calls on a model (hasWall, setWall, resize, elementsOn ...) is here with the Line
 * meaning, so `S.model` is either one of the two.
 *
 * Browser: window.RCJLineModel. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(require("./rescue_map_model.js"));
  else root.RCJLineModel = factory(root.RCJMapModel);
})(this, function (M) {
  "use strict";

  const { SIDES, DELTA, PlacementError, canonicalEdge, isBorder, defaultAttrs } = M;
  const DESIGN_KEYS = ["image", "paths", "attrs", "zone", "goal", "name", "drawing"];
  const MAX_COUNT = 99;
  const BORDER_MESSAGE = "The outer edge of the map can't have a wall.";

  function fail(message) {
    throw new PlacementError(message);
  }

  function spotOf(doc, tile) {
    const [x, y, z] = tile;
    if (!M.inside(doc, x, y, z)) fail("That is not a tile of this map.");
    return [x, y, z];
  }

  function same(a, b) {
    return a[0] === b[0] && a[1] === b[1] && a[2] === b[2];
  }

  function tileAt(doc, tile) {
    return doc.tiles.find((t) => t.x === tile[0] && t.y === tile[1] && t.z === tile[2]) || null;
  }

  function existing(doc, tile) {
    const found = tileAt(doc, spotOf(doc, tile));
    if (!found) fail("Place a tile there first.");
    return found;
  }

  function designOf(doc, tile) {
    const found = tileAt(doc, tile);
    return found ? doc.tile_set.designs[found.design] || null : null;
  }

  function isZone(doc, tile) {
    const design = designOf(doc, tile);
    return !!(design && design.zone);
  }

  // --- tiles ---------------------------------------------------------------------------------

  function empty(value) {
    return value === null || value === undefined || value === "" || value === false || (typeof value === "object" && !Array.isArray(value) && !Object.keys(value).length);
  }

  function embedded(design) {
    const out = {};
    DESIGN_KEYS.forEach((k) => { if (!empty(design[k])) out[k] = M.clone(design[k]); });
    if (out.image === undefined) out.image = "";
    if (out.paths === undefined) out.paths = {};
    if (out.attrs === undefined) out.attrs = {};
    if (out.zone === undefined) out.zone = false;
    return out;
  }

  // A wall of the zone belongs to a zone tile: take away those that touch none any more.
  function dropOrphanWalls(doc) {
    doc.walls = doc.walls.filter((w) => {
      const beside = w.side === "north" ? [w.x, w.y - 1, w.z] : [w.x - 1, w.y, w.z];
      return isZone(doc, [w.x, w.y, w.z]) || isZone(doc, beside);
    });
  }

  function pruneDesigns(doc) {
    const used = new Set(doc.tiles.map((t) => t.design));
    Object.keys(doc.tile_set.designs).forEach((k) => { if (!used.has(k)) delete doc.tile_set.designs[k]; });
  }

  function blankTile(x, y, z, design) {
    return {
      x, y, z, design, rotation: 0, index: [], next: [], next_dir: [],
      level_up: null, level_down: null, evac_entrance: null, evac_exit: null,
    };
  }

  // Put the design `designId` of `palette` (id -> design) on `tile`. A tile already there is replaced and
  // keeps its turn, its floor changes and what is placed on it; a new tile is not turned.
  function placeTile(doc, palette, designId, tile) {
    const [x, y, z] = spotOf(doc, tile);
    const design = palette[designId];
    if (!design) fail("That tile is not in the tile set.");
    doc.tile_set.designs[designId] = embedded(design);
    const old = tileAt(doc, [x, y, z]);
    if (!old) {
      doc.tiles.push(blankTile(x, y, z, designId));
      doc.tiles.sort((a, b) => a.z - b.z || a.y - b.y || a.x - b.x);
    } else {
      old.design = designId;
    }
    dropOrphanWalls(doc);
    pruneDesigns(doc);
    return tileAt(doc, [x, y, z]);
  }

  // Turn the tile by `quarters` quarter turns clockwise; its new rotation (0, 90, 180, 270).
  function rotateTile(doc, tile, quarters) {
    const found = existing(doc, tile);
    found.rotation = ((((found.rotation + 90 * (quarters === undefined ? 1 : quarters)) % 360) + 360) % 360);
    return found.rotation;
  }

  // Take the tile off the map with what is placed on it, its start marks and the zone walls it carried.
  function removeTile(doc, tile) {
    const found = tileAt(doc, spotOf(doc, tile));
    if (!found) fail("There is no tile there.");
    const spot = [found.x, found.y, found.z];
    doc.tiles.splice(doc.tiles.indexOf(found), 1);
    doc.elements = doc.elements.filter((e) => !same(e.tile, spot));
    ["start", "start2"].forEach((key) => {
      const mark = doc[key];
      if (mark && same([mark.x, mark.y, mark.z], spot)) doc[key] = null;
    });
    dropOrphanWalls(doc);
    pruneDesigns(doc);
  }

  // Make `tile` the start tile (`which` "start") or the restart tile after the evacuation zone ("start2").
  function setStart(doc, tile, which) {
    const found = existing(doc, tile);
    doc[which || "start"] = { x: found.x, y: found.y, z: found.z };
  }

  function clearStart(doc, which) {
    doc[which || "start"] = null;
  }

  // Make the tile lead up (`which` "up") or down ("down") a floor through `side` (null: it does not).
  // A side leads one way: the other direction gives it up.
  function setLevel(doc, tile, which, side) {
    const found = existing(doc, tile);
    if (which !== "up" && which !== "down") fail("Choose up or down.");
    if (side !== null && side !== undefined && !SIDES.includes(side)) fail("Choose a tile edge.");
    if (side !== null && side !== undefined) {
      if (which === "up" && found.z + 1 >= doc.size.floors) fail("There is no floor above.");
      if (which === "down" && found.z === 0) fail("There is no floor below.");
      const other = which === "up" ? "level_down" : "level_up";
      if (found[other] === side) found[other] = null;
    }
    found["level_" + which] = side === undefined ? null : side;
  }

  // --- elements ------------------------------------------------------------------------------

  function countAttribute(type) {
    return ((type && type.attributes) || []).find((a) => a.key === "count" && (a.source === undefined || a.source === null || a.source === "map")) || null;
  }

  // "<type>@x,y,z#<n>" with the lowest n above every n the map has used for it.
  function nextId(doc, typeId, spot) {
    const base = typeId + "@" + spot[0] + "," + spot[1] + "," + spot[2] + "#";
    const used = doc.elements
      .filter((e) => e.id.startsWith(base) && /^\d+$/.test(e.id.slice(base.length)))
      .map((e) => parseInt(e.id.slice(base.length), 10));
    return base + (used.length ? Math.max(...used) + 1 : 0);
  }

  function here(doc, typeId, spot) {
    return doc.elements.filter((e) => e.type === typeId && same(e.tile, spot));
  }

  // Add one placement of `typeId` on the placed tile `tile`. A type with a `count` attribute counts up
  // (an obstacle, a speed bump); any other type is placed once.
  function placeElement(doc, types, typeId, tile) {
    const type = types[typeId];
    if (!type) fail("That element type is not known here.");
    const kind = (type.store || {}).kind;
    if (kind === "start") fail("Set the start tile with the Tile tool.");
    if (kind === "graphics") fail(type.name + " comes from the tile picture, not from a placement.");
    const spot = spotOf(doc, tile);
    existing(doc, spot);
    const found = here(doc, typeId, spot);
    const counted = countAttribute(type);
    if (found.length && !counted) fail(type.name + " is already placed there.");
    if (found.length) {
      const element = found[0];
      const n = element.attrs.count === undefined ? 1 : element.attrs.count;
      const max = Math.min(counted.max === undefined ? MAX_COUNT : counted.max, MAX_COUNT);
      if (n >= max) fail(type.name + " can't be placed more often on one tile.");
      element.attrs.count = n + 1;
      return element;
    }
    const element = { id: nextId(doc, typeId, spot), type: typeId, tile: spot, attrs: defaultAttrs(type) };
    doc.elements.push(element);
    return element;
  }

  // Take one placement of `typeId` off `tile` (a count goes down by one).
  function removeElement(doc, types, typeId, tile) {
    const type = types[typeId] || { name: typeId };
    const found = here(doc, typeId, tile);
    if (!found.length) fail("There is no " + type.name + " there.");
    const element = found[found.length - 1];
    const n = element.attrs.count === undefined ? 1 : element.attrs.count;
    if (countAttribute(type) && Number.isInteger(n) && n > 1) element.attrs.count = n - 1;
    else doc.elements.splice(doc.elements.indexOf(element), 1);
  }

  // --- the evacuation zone's walls -----------------------------------------------------------

  // Whether a wall is drawn on the edge (the field's border is no wall of a Line map).
  function hasWall(doc, x, y, z, side) {
    if (isBorder(doc, x, y, z, side)) return false;
    const [wx, wy, wz, ws] = canonicalEdge(x, y, z, side);
    return doc.walls.some((w) => w.x === wx && w.y === wy && w.z === wz && w.side === ws);
  }

  // Set or clear the wall on the edge `side` of `tile`; whether anything changed. A wall goes only on
  // an edge that touches an evacuation-zone tile.
  function setWall(doc, tile, side, on) {
    const [x, y, z] = spotOf(doc, tile);
    if (!SIDES.includes(side)) fail("Choose a tile edge.");
    if (isBorder(doc, x, y, z, side)) fail(BORDER_MESSAGE);
    if (hasWall(doc, x, y, z, side) === !!on) return false;
    const [wx, wy, wz, ws] = canonicalEdge(x, y, z, side);
    if (on) {
      const [dx, dy] = DELTA[side];
      if (!(isZone(doc, [x, y, z]) || isZone(doc, [x + dx, y + dy, z]))) fail("A wall can only go on an edge that touches the evacuation zone.");
      doc.walls.push({ x: wx, y: wy, z: wz, side: ws });
      doc.walls.sort(M.wallOrder);
    } else {
      doc.walls = doc.walls.filter((w) => !(w.x === wx && w.y === wy && w.z === wz && w.side === ws));
    }
    return true;
  }

  // --- the map as a whole --------------------------------------------------------------------

  // Resize to width x length x floors, dropping what is outside with what hangs on it.
  function resize(doc, width, length, floors) {
    doc.size = { width, length, floors };
    const keep = (o) => M.inside(doc, o.x, o.y, o.z);
    doc.tiles = doc.tiles.filter(keep);
    doc.tiles.forEach((t) => {
      if (t.level_up && t.z + 1 >= floors) t.level_up = null;
    });
    doc.elements = doc.elements.filter((e) => M.inside(doc, e.tile[0], e.tile[1], e.tile[2]) && tileAt(doc, e.tile));
    ["start", "start2"].forEach((key) => { if (doc[key] && !(keep(doc[key]) && tileAt(doc, [doc[key].x, doc[key].y, doc[key].z]))) doc[key] = null; });
    doc.walls = doc.walls.filter(keep);
    dropOrphanWalls(doc);
    pruneDesigns(doc);
  }

  return Object.assign({}, M, {
    BORDER_MESSAGE, MAX_COUNT,
    tileAt, designOf, isZone, placeTile, rotateTile, removeTile, setStart, clearStart, setLevel,
    placeElement, removeElement, countAttribute, hasWall, setWall, resize,
  });
});
