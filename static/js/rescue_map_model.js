/*
 * The map document (`rcj-rescue-map` version 1) in the browser, and the edits the builders make to
 * it. The twin of rescue/maps/format.py (the shape) and rescue/maps/maze_placement.py (the rules of
 * placing): rescue/tests/fixtures/maze_placement.json holds cases both must answer the same way.
 * No DOM: the builders (rescue_map_builder.js) draw from a document and call these to change it.
 *
 * Coordinates are tile indexes (x, y from the north-west corner, z the floor); a wall belongs to
 * the tile on its north or west side, the field's outer wall is implicit and cannot be changed.
 * What a type is comes from the element types in force (`types`: id -> type, see typeMap), never
 * from its name: `place` says where it sits, its `flags` what the algorithms read, its
 * `attributes` what a placement has.
 *
 * Browser: window.RCJMapModel. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(require("./rescue_cognitive_rings.js"));
  else root.RCJMapModel = factory(root.RCJRings);
})(this, function (Rings) {
  "use strict";

  const SIDES = ["north", "east", "south", "west"];
  const DELTA = { north: [0, -1], east: [1, 0], south: [0, 1], west: [-1, 0] };
  const OPPOSITE = { north: "south", east: "west", south: "north", west: "east" };
  // Types the Maze Entry league has no use for (rescue/maps/elements.py ENTRY_REFUSED).
  const ENTRY_REFUSED = ["steps", "ramp", "blue"];

  class PlacementError extends Error {}

  function fail(message) {
    throw new PlacementError(message);
  }

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function typeMap(list) {
    const out = {};
    (list || []).forEach((t) => { out[t.id] = t; });
    return out;
  }

  function key(x, y, z) {
    return x + "," + y + "," + z;
  }

  function tileKey(spot) {
    return key(spot[0], spot[1], spot[2]);
  }

  function parseKey(text) {
    return String(text).split(",").map((n) => parseInt(n, 10));
  }

  function size(doc) {
    return [doc.size.width, doc.size.length, doc.size.floors];
  }

  function inside(doc, x, y, z) {
    return x >= 0 && y >= 0 && z >= 0 && x < doc.size.width && y < doc.size.length && z < doc.size.floors;
  }

  function spotOf(doc, tile) {
    const [x, y, z] = tile;
    if (!inside(doc, x, y, z)) fail("That is not a tile of this map.");
    return [x, y, z];
  }

  function onEdge(type) {
    return !!type && (type.place === "edge" || type.place === "wall");
  }

  function flag(type, name) {
    return !!(type && type.flags && type.flags[name]);
  }

  // --- walls ---------------------------------------------------------------------------------

  // The one name of an edge: north or west of the tile that owns it.
  function canonicalEdge(x, y, z, side) {
    if (side === "east") return [x + 1, y, z, "west"];
    if (side === "south") return [x, y + 1, z, "north"];
    return [x, y, z, side];
  }

  function isBorder(doc, x, y, z, side) {
    const [dx, dy] = DELTA[side];
    return !(x + dx >= 0 && x + dx < doc.size.width && y + dy >= 0 && y + dy < doc.size.length);
  }

  function wallIndex(doc, x, y, z, side) {
    const [wx, wy, wz, ws] = canonicalEdge(x, y, z, side);
    return doc.walls.findIndex((w) => w.x === wx && w.y === wy && w.z === wz && w.side === ws);
  }

  function hasWall(doc, x, y, z, side) {
    return isBorder(doc, x, y, z, side) || wallIndex(doc, x, y, z, side) >= 0;
  }

  function wallOrder(a, b) {
    return a.z - b.z || a.y - b.y || a.x - b.x || (a.side !== "north") - (b.side !== "north");
  }

  // Set or clear the wall on edge `side` of `tile`; whether anything changed.
  function setWall(doc, tile, side, on) {
    const [x, y, z] = spotOf(doc, tile);
    if (!SIDES.includes(side)) fail("Choose a tile edge.");
    if (isBorder(doc, x, y, z, side)) fail("The outer wall can't be changed.");
    const at = wallIndex(doc, x, y, z, side);
    if ((at >= 0) === !!on) return false;
    if (on) {
      const [wx, wy, wz, ws] = canonicalEdge(x, y, z, side);
      doc.walls.push({ x: wx, y: wy, z: wz, side: ws });
      doc.walls.sort(wallOrder);
    } else {
      doc.walls.splice(at, 1);
    }
    return true;
  }

  // --- attributes ----------------------------------------------------------------------------

  function ringsAttribute(type) {
    return ((type && type.attributes) || []).find((a) => a.kind === "rings") || null;
  }

  // What a new placement starts with (rescue/maps/maze_placement.py default_attrs).
  function defaultAttrs(type) {
    const attrs = {};
    ((type && type.attributes) || []).forEach((attr) => {
      if (!(attr.source === undefined || attr.source === null || attr.source === "map" || attr.source === "rings")) return;
      if (attr.kind === "choice" && attr.source !== "rings") {
        if ((attr.options || []).length) attrs[attr.key] = attr.options[0];
      } else if (attr.kind === "number") {
        attrs[attr.key] = attr.default !== undefined ? attr.default : attr.min !== undefined ? attr.min : 0;
      } else if (attr.kind === "tick") {
        attrs[attr.key] = false;
      } else if (attr.kind === "rings") {
        attrs[attr.key] = Rings.blank(attr.rings);
        if (attr.decides) attrs[attr.decides] = Rings.state(attrs[attr.key], attr.rings);
      }
    });
    return attrs;
  }

  // --- elements, the start tile, floor changes ----------------------------------------------

  function elementsOn(doc, tile) {
    return doc.elements.filter((e) => e.tile[0] === tile[0] && e.tile[1] === tile[1] && e.tile[2] === tile[2]);
  }

  function elementAt(doc, tile, edge) {
    return elementsOn(doc, tile).find((e) => (e.edge || null) === (edge || null)) || null;
  }

  function isStart(doc, tile) {
    const s = doc.start;
    return !!s && s.x === tile[0] && s.y === tile[1] && s.z === tile[2];
  }

  function elementId(doc, typeId, tile, edge) {
    const base = typeId + "@" + key(tile[0], tile[1], tile[2]) + "#" + (edge || 0);
    const used = new Set(doc.elements.map((e) => e.id));
    let candidate = base;
    for (let n = 2; used.has(candidate); n += 1) candidate = base + "-" + n;
    return candidate;
  }

  // Add one placement of `typeId` on `tile` (and `edge` for a type that sits on an edge); the new element.
  function place(doc, types, typeId, tile, edge) {
    const type = types[typeId];
    if (!type) fail("That element type is not known here.");
    const name = type.name;
    if (type.store && type.store.kind === "start") fail("Set the start tile with the Tile tool.");
    const spot = spotOf(doc, tile);
    const edged = onEdge(type);
    if (edged && !SIDES.includes(edge)) fail("Choose a tile edge for " + name + ".");
    edge = edged ? edge : null;
    if (doc.league_type === "entry") {
      if (ENTRY_REFUSED.includes(typeId)) fail("Rescue Maze Entry has no ramps, stairs or blue tiles.");
      if (edged) fail("Rescue Maze Entry has no victims on the map.");
    }
    const here = elementsOn(doc, spot);
    if (here.some((e) => e.type === typeId && (e.edge || null) === edge)) fail(name + " is already placed there.");
    if (edged) {
      if (here.some((e) => e.edge === edge)) fail("There is already an element on the " + edge + " edge.");
    } else {
      const blocking = here.filter((e) => !e.edge && types[e.type]).map((e) => types[e.type]);
      if (flag(type, "no_entry") && blocking.length) fail(name + " can't share a tile with another tile type.");
      const walled = blocking.find((t) => flag(t, "no_entry"));
      if (walled) fail(name + " can't go on a " + walled.name + ".");
      if (flag(type, "no_entry") && isStart(doc, spot)) fail("A " + name + " can't be the start tile.");
    }
    const element = { id: elementId(doc, typeId, spot, edge), type: typeId, tile: spot };
    if (edge) element.edge = edge;
    element.attrs = defaultAttrs(type);
    doc.elements.push(element);
    return element;
  }

  function remove(doc, types, typeId, tile, edge) {
    const type = types[typeId] || { name: typeId };
    edge = onEdge(type) ? edge : null;
    const found = elementsOn(doc, tile).filter((e) => e.type === typeId && (e.edge || null) === (edge || null));
    if (!found.length) fail("There is no " + type.name + " there.");
    doc.elements.splice(doc.elements.indexOf(found[found.length - 1]), 1);
  }

  function setStart(doc, types, tile) {
    const spot = spotOf(doc, tile);
    elementsOn(doc, spot).forEach((e) => {
      if (flag(types[e.type], "no_entry")) fail("The start tile can't be a " + types[e.type].name + ".");
    });
    doc.start = { x: spot[0], y: spot[1], z: spot[2] };
  }

  function clearStart(doc) {
    doc.start = null;
  }

  // Make `tile` lead to `floor` (null, or the tile's own floor: no floor change).
  function setStairs(doc, tile, floor) {
    const [x, y, z] = spotOf(doc, tile);
    if (floor !== null && floor !== undefined && !(floor >= 0 && floor < doc.size.floors)) fail("That floor is not on this map.");
    doc.tiles = doc.tiles.filter((t) => !(t.x === x && t.y === y && t.z === z));
    if (floor === null || floor === undefined || floor === z) return;
    doc.tiles.push({ x, y, z, stairs_to: floor });
    doc.tiles.sort((a, b) => a.z - b.z || a.y - b.y || a.x - b.x);
  }

  function stairsOf(doc, tile) {
    const t = doc.tiles.find((s) => s.x === tile[0] && s.y === tile[1] && s.z === tile[2]);
    return t ? t.stairs_to : null;
  }

  // Whether robots may not enter the tile (a type on it has the `no_entry` flag).
  function blocked(doc, types, tile) {
    return elementsOn(doc, tile).some((e) => !e.edge && flag(types[e.type], "no_entry"));
  }

  // --- the map as a whole --------------------------------------------------------------------

  // Resize to width x length x floors, dropping what is outside (and a floor change to a lost floor).
  function resize(doc, width, length, floors) {
    doc.size = { width, length, floors };
    const keep = (o) => inside(doc, o.x, o.y, o.z);
    doc.walls = doc.walls.filter((w) => keep(w) && !(w.side === "north" && w.y === 0) && !(w.side === "west" && w.x === 0));
    doc.tiles = doc.tiles.filter((t) => keep(t) && t.stairs_to < floors);
    doc.elements = doc.elements.filter((e) => inside(doc, e.tile[0], e.tile[1], e.tile[2]));
    if (doc.start && !keep(doc.start)) doc.start = null;
  }

  function create(league, width, length, floors) {
    return {
      format: "rcj-rescue-map", version: 1, league, name: "", duration: 480, finished: false,
      size: { width, length, floors }, start: null, league_type: "standard",
      tiles: [], walls: [], elements: [],
    };
  }

  // A short sentence for a tile ("(2, 3)" or "(2, 3) on floor 1": columns and rows count from 1 for people).
  function tileName(tile) {
    return "(" + (tile[0] + 1) + ", " + (tile[1] + 1) + ")" + (tile[2] ? " on floor " + tile[2] : "");
  }

  return {
    SIDES, DELTA, OPPOSITE, ENTRY_REFUSED, PlacementError,
    clone, typeMap, key, tileKey, parseKey, size, inside, onEdge, flag,
    canonicalEdge, isBorder, hasWall, setWall, defaultAttrs, ringsAttribute,
    elementsOn, elementAt, elementId, isStart, place, remove, setStart, clearStart, setStairs, stairsOf, blocked,
    resize, create, tileName, wallOrder,
  };
});
