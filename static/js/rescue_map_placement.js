/**
 * Placing elements on a Line map: where each kind of element type lives and the rules around it.
 *
 * The browser's twin of rescue/maps/elements.py (the same rules, the same words); the cases in
 * rescue/tests/fixtures/map_elements.json must give the same answer in both. An element type says
 * where its placements are kept (`store`): a count or a flag on a tile (a Line ramp is
 * `tile.items.rampPoints`), or `definition.elements` for a type the rule set added
 * (`{id: "<type>@x,y,z#<n>", type, tile}`). Maze maps are placed on in rescue_map_model.js.
 *
 * Browser: window.RCJMapPlacement. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.RCJMapPlacement = factory();
})(this, function () {
  "use strict";

  const ELEMENT_ID = /^([^@#]+)@(\d+,\d+,\d+)#(\d+)$/;

  class PlacementError extends Error {}

  function tileKey(x, y, z) {
    return x + "," + y + "," + z;
  }

  function parseTile(key) {
    const parts = String(key).split(",");
    const nums = parts.map((p) => (/^-?\d+$/.test(p.trim()) ? parseInt(p, 10) : NaN));
    if (parts.length !== 3 || nums.some(Number.isNaN)) throw new PlacementError("That is not a tile.");
    return nums;
  }

  function isTileSpot(definition, x, y, z) {
    const width = definition.width || 1;
    const length = definition.length || 1;
    const height = definition.height || 1;
    return z >= 0 && z < height && x >= 0 && x < width && y >= 0 && y < length;
  }

  function tileOf(definition, key) {
    const [x, y, z] = parseTile(key);
    if (!isTileSpot(definition, x, y, z)) throw new PlacementError("That is not a tile of this map.");
    return (definition.tiles || {})[tileKey(x, y, z)] || null;
  }

  // A path like "items.obstacles": the dict holding the last part, made on the way when `make`.
  function walk(tile, path, make) {
    const parts = path.split(".");
    const last = parts.pop();
    let node = tile;
    for (const part of parts) {
      if (make && !(node[part] && typeof node[part] === "object")) node[part] = {};
      node = node[part] && typeof node[part] === "object" ? node[part] : {};
    }
    return [node, last];
  }

  function elementsAt(definition, typeId, key) {
    return (definition.elements || []).filter((e) => e.type === typeId && e.tile === key);
  }

  function nextElementId(definition, typeId, key) {
    let max = -1;
    (definition.elements || []).forEach((e) => {
      const m = ELEMENT_ID.exec(e.id);
      if (m && m[1] === typeId && m[2] === key) max = Math.max(max, parseInt(m[3], 10));
    });
    return typeId + "@" + key + "#" + (max + 1);
  }

  function place(definition, kind, type, key) {
    const store = type.store;
    const name = type.name;
    if (store.kind === "graphics") {
      throw new PlacementError(name + " comes from the tile picture, not from a placement.");
    }
    const tile = tileOf(definition, key);
    if (!tile) throw new PlacementError("Place a tile there first.");
    if (store.kind === "element") {
      if (elementsAt(definition, type.id, key).length) throw new PlacementError(name + " is already placed there.");
      if (!definition.elements) definition.elements = [];
      definition.elements.push({ id: nextElementId(definition, type.id, key), type: type.id, tile: key });
      return;
    }
    const [parent, last] = walk(tile, store.path, true);
    if (store.kind === "count") {
      parent[last] = (parseInt(parent[last], 10) || 0) + 1;
      return;
    }
    if (parent[last]) throw new PlacementError(name + " is already placed there.");
    parent[last] = true;
  }

  function remove(definition, kind, type, key) {
    const store = type.store;
    const name = type.name;
    const nothing = () => new PlacementError("There is no " + name + " there.");
    if (store.kind === "element") {
      const found = elementsAt(definition, type.id, key);
      if (!found.length) throw nothing();
      definition.elements.splice(definition.elements.indexOf(found[found.length - 1]), 1);
      return;
    }
    const tile = tileOf(definition, key);
    if (!tile) throw nothing();
    if (store.kind === "graphics") throw new PlacementError(name + " comes from the tile picture, not from a placement.");
    const [parent, last] = walk(tile, store.path, false);
    if (!parent[last]) throw nothing();
    parent[last] = store.kind === "count" ? parseInt(parent[last], 10) - 1 : false;
  }

  // Where `type` is placed: {tile, n, id?} in tile order (floor, then row, then column).
  function placements(definition, kind, type) {
    const store = type.store;
    if (store.kind === "element") {
      return (definition.elements || [])
        .filter((e) => e.type === type.id)
        .map((e) => ({ tile: e.tile, n: 1, id: e.id }));
    }
    const tiles = definition.tiles || {};
    const keys = Object.keys(tiles).sort((a, b) => {
      const p = parseTile(a);
      const q = parseTile(b);
      return p[2] - q[2] || p[1] - q[1] || p[0] - q[0];
    });
    const found = [];
    keys.forEach((k) => {
      const [parent, last] = walk(tiles[k], store.path, false);
      const n = parseInt(parent[last], 10) || (parent[last] === true ? 1 : 0);
      if (n) found.push({ tile: k, n });
    });
    return found;
  }

  function count(definition, kind, type) {
    return placements(definition, kind, type).reduce((sum, p) => sum + p.n, 0);
  }

  return { PlacementError, tileKey, parseTile, isTileSpot, place, remove, placements, count };
});
