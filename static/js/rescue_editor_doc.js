/*
 * The map document in the browser: the twin of rescue/maps/format.py (version 2) as far as an editor
 * reads and edits it. Helpers for tiles, edges, types and floors; the rules of placing live in
 * rescue_editor_place.js (Maze) and rescue_editor_line.js (Line), checked against the same fixtures
 * as the Python (rescue/tests/fixtures/*_placement.json).
 *
 * Coordinates: x and y count from 0 at the north-west corner, z is the floor. A wall has one name,
 * `north` (the edge above tile x, y) or `west` (the edge left of it); the border and the edges round
 * a hole are implicit and never stored.
 *
 * Browser: window.RCJEditor.doc.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});

  const SIDES = ["north", "east", "south", "west"];
  const CORNERS = ["ne", "se", "sw", "nw"];
  const DELTA = { north: [0, -1], east: [1, 0], south: [0, 1], west: [-1, 0] };
  const OPPOSITE = { north: "south", east: "west", south: "north", west: "east" };
  const FLOOR_CHANGE = "floor_change";
  // What a Maze entry league's map has no use for.
  const ENTRY_REFUSED = ["stair", "ramp", "blue"];

  // Each side and corner as a word in a sentence.
  const WHERE_NAMES = {
    north: pgettext("tile edge", "north"), east: pgettext("tile edge", "east"),
    south: pgettext("tile edge", "south"), west: pgettext("tile edge", "west"),
    ne: pgettext("tile corner", "ne"), se: pgettext("tile corner", "se"),
    sw: pgettext("tile corner", "sw"), nw: pgettext("tile corner", "nw"),
  };

  class PlacementError extends Error {}

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function key(x, y, z) {
    return x + "," + y + "," + z;
  }

  function parseKey(text) {
    const part = String(text).split(",").map(Number);
    if (part.length !== 3 || part.some((n) => !Number.isInteger(n))) throw new PlacementError(gettext("That is not a tile."));
    return part;
  }

  // The text of a value with sorted keys: two documents that mean the same give the same text.
  function stable(value) {
    return JSON.stringify(value, (_k, v) =>
      v && typeof v === "object" && !Array.isArray(v)
        ? Object.keys(v).sort().reduce((o, k) => { o[k] = v[k]; return o; }, {})
        : v
    );
  }

  function size(doc) {
    return [doc.size.width, doc.size.length, doc.size.floors];
  }

  function isHole(doc, x, y) {
    return doc.holes.some((h) => h[0] === x && h[1] === y);
  }

  function holeSet(doc) {
    return new Set(doc.holes.map((h) => h[0] + "," + h[1]));
  }

  // Whether (x, y, z) is a tile of the map: on the grid, on a floor and not taken out.
  function inside(doc, x, y, z) {
    return x >= 0 && x < doc.size.width && y >= 0 && y < doc.size.length && z >= 0 && z < doc.size.floors && !isHole(doc, x, y);
  }

  function spotOf(doc, tile) {
    const [x, y, z] = tile;
    if (!inside(doc, x, y, z)) throw new PlacementError(gettext("That is not a tile of this map."));
    return [x, y, z];
  }

  // The one name of a tile edge: `north` or `west` of the tile that owns it.
  function canonicalEdge(x, y, z, side) {
    if (side === "east") return [x + 1, y, z, "west"];
    if (side === "south") return [x, y + 1, z, "north"];
    return [x, y, z, side];
  }

  // Whether the edge `side` of tile (x, y, z) is the field's outer wall: the edge of the map, or the
  // edge between the tile and a hole.
  function isBorder(doc, x, y, z, side) {
    const [dx, dy] = DELTA[side];
    const nx = x + dx;
    const ny = y + dy;
    return !(nx >= 0 && nx < doc.size.width && ny >= 0 && ny < doc.size.length) || isHole(doc, nx, ny);
  }

  function wallIndex(doc, wx, wy, wz, wside) {
    return doc.walls.findIndex((w) => w.x === wx && w.y === wy && w.z === wz && w.side === wside);
  }

  function sortWalls(doc) {
    doc.walls.sort((a, b) => a.z - b.z || a.y - b.y || a.x - b.x || (a.side !== "north") - (b.side !== "north"));
  }

  function typesOf(doc) {
    const out = {};
    doc.types.forEach((t) => { out[t.id] = t; });
    return out;
  }

  function effect(type, name) {
    return !!(type && type.effects && type.effects[name]);
  }

  function whereOf(element) {
    return element.wall || element.corner || null;
  }

  function whereKey(type) {
    return type.placement === "wall" ? "wall" : type.placement === "corner" ? "corner" : null;
  }

  const PLACE_ORDER = {};
  SIDES.concat(CORNERS).forEach((p, n) => { PLACE_ORDER[p] = n; });

  // The elements in the order the judge's rows use: by tile (x, then y, then floor), then wall or
  // corner (north, east, south, west, ne, se, sw, nw), then id.
  function sortElements(doc) {
    return doc.elements.slice().sort((a, b) =>
      a.tile[0] - b.tile[0] || a.tile[1] - b.tile[1] || a.tile[2] - b.tile[2] ||
      (PLACE_ORDER[whereOf(a)] ?? -1) - (PLACE_ORDER[whereOf(b)] ?? -1) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  }

  // The tiles [x, y, z] holding an element of a type with `role` (D86), floor by floor, row by row
  // (rescue/elements/schema.py role_tiles): the Maze start is the one of role "start".
  function roleTiles(doc, role) {
    const ids = new Set(doc.types.filter((t) => t.role === role).map((t) => t.id));
    const found = new Map();
    doc.elements.forEach((e) => { if (ids.has(e.type)) found.set(e.tile.join(), e.tile); });
    return Array.from(found.values()).sort((a, b) => a[2] - b[2] || a[1] - b[1] || a[0] - b[0]);
  }

  function elementsOn(doc, tile) {
    return doc.elements.filter((e) => e.tile[0] === tile[0] && e.tile[1] === tile[1] && e.tile[2] === tile[2]);
  }

  // Every tile that changes floor and the floor it leads to, the stored floor changes and their derived
  // partners (a stored one wins over a partner): a Map of "x,y,z" to the floor.
  function floorLinks(doc) {
    const own = new Map();
    doc.elements.forEach((e) => { if (e.type === FLOOR_CHANGE) own.set(key(...e.tile), e.attrs.to); });
    const links = new Map(own);
    own.forEach((to, k) => {
      const [x, y, z] = parseKey(k);
      const partner = key(x, y, to);
      if (!links.has(partner)) links.set(partner, z);
    });
    return links;
  }

  // The partner a floor change shows on its target floor: the same x, y there.
  function partners(doc) {
    const out = [];
    doc.elements.forEach((e) => {
      if (e.type === FLOOR_CHANGE) out.push({ source: e, tile: [e.tile[0], e.tile[1], e.attrs.to], back: e.tile[2] });
    });
    return out;
  }

  // --- the options of a type (the twin of rescue/elements/options.py) --------------------------

  // The option the placement names, else the type's first; null when the type has none.
  function optionOf(type, element) {
    const options = type.options || [];
    return options.find((o) => element && o.id === element.option) || options[0] || null;
  }

  function hasRings(option) {
    return !!(option && option.icon && option.icon.kind === "rings");
  }

  // {key, rule}: the type's rings attribute and the rule its options make of it, so that the state
  // of a pattern is the name of the option it gives; null when no option has rings.
  function ringRule(type) {
    const field = (type.fields || []).find((f) => f.kind === "rings");
    const ringed = (type.options || []).filter(hasRings);
    if (!field || !ringed.length) return null;
    const colours = {};
    Object.keys(field.rings.colours).sort().forEach((c) => { colours[c] = field.rings.colours[c]; });
    const states = {};
    ringed.forEach((o) => { if (o.icon.sum !== "other") states[o.name] = o.icon.sum; });
    const other = ringed.find((o) => o.icon.sum === "other");
    return { key: field.key, rule: { colours, count: field.rings.count, states, other: other ? other.name : "" } };
  }

  // A ring pattern that gives `option` (rng: which one; none: always the same, the lowest); null
  // when the option has no rings.
  function ringsOf(type, option, rng, previous) {
    const ring = ringRule(type);
    if (!ring || !hasRings(option)) return null;
    return root.RCJRings.pattern(option.name, ring.rule, rng || (() => 0), previous);
  }

  // The option a ring pattern gives, or null.
  function optionOfRings(type, pattern) {
    const ring = ringRule(type);
    const name = ring && root.RCJRings.state(pattern, ring.rule);
    return (name && type.options.find((o) => o.name === name)) || null;
  }

  // What a new placement of the type starts with: the first option of a choice, a number's minimum,
  // a tick off, empty text, rings that give the type's first option (else all the colour worth
  // nothing).
  function defaultAttrs(type) {
    const attrs = {};
    const first = optionOf(type, null);
    type.fields.forEach((f) => {
      if (f.kind === "choice") attrs[f.key] = f.options[0];
      else if (f.kind === "number") attrs[f.key] = f.default !== undefined ? f.default : f.min !== undefined ? f.min : 0;
      else if (f.kind === "tick") attrs[f.key] = false;
      else if (f.kind === "text") attrs[f.key] = "";
      else if (f.kind === "rings") attrs[f.key] = (first && ringsOf(type, first)) || root.RCJRings.blank(f.rings);
    });
    return attrs;
  }

  // `<type>@x,y,z#<wall, corner or 0>`, with -2, -3 ... added when the id is taken.
  function elementId(doc, typeId, tile, where) {
    const base = typeId + "@" + tile[0] + "," + tile[1] + "," + tile[2] + "#" + (where || 0);
    const used = new Set(doc.elements.map((e) => e.id));
    let candidate = base;
    let n = 1;
    while (used.has(candidate)) {
      n += 1;
      candidate = base + "-" + n;
    }
    return candidate;
  }

  function empty(league, opts) {
    const o = opts || {};
    const doc = {
      format: "rcj-rescue-map", version: 2, league, name: o.name || "", finished: false,
      size: { width: o.width || 4, length: o.length || 4, floors: o.floors || 1 },
      holes: [], types: o.types || [], walls: [], elements: [],
    };
    doc.league_type = "standard";
    if (league === "line") Object.assign(doc, { start: null, tile_set: { id: "", designs: {} }, tiles: [], path: { count: 0, evacuation_lop_index: 0 }, victims: { live: 0, dead: 0 } });
    return doc;
  }

  E.doc = {
    SIDES, CORNERS, WHERE_NAMES, DELTA, OPPOSITE, FLOOR_CHANGE, ENTRY_REFUSED, PlacementError,
    clone, key, parseKey, stable, size, isHole, holeSet, inside, spotOf, canonicalEdge, isBorder,
    wallIndex, sortWalls, typesOf, effect, roleTiles, whereOf, whereKey, elementsOn, sortElements, floorLinks, partners,
    optionOf, hasRings, ringRule, ringsOf, optionOfRings, defaultAttrs, elementId, empty,
  };
})(this);
