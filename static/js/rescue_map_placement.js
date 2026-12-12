/**
 * Placing elements on a map: where each kind of element type lives and the rules around it.
 *
 * The browser's twin of rescue/maps/elements.py (the same rules, the same words); the cases in
 * rescue/tests/fixtures/map_elements.json must give the same answer in both. An element type says
 * where its placements are kept (`store`): a count or a flag on a tile (a Line ramp is
 * `tile.items.rampPoints`), a victim marker on a Maze tile edge (the marker is the type's id), or `definition.elements` for a
 * type the rule set added (`{id: "<type>@x,y,z#<n>", type, tile, edge?}`).
 *
 * Browser: window.RCJMapPlacement. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.RCJMapPlacement = factory();
})(this, function () {
  "use strict";

  const EDGES = ["top", "right", "bottom", "left"];
  const FLAGS = ["checkpoint", "black", "speedbump", "blue", "red", "ramp", "steps"];
  const ENTRY_REFUSED = ["steps", "ramp", "blue"];
  const ELEMENT_ID = /^([^@#]+)@(\d+,\d+,\d+)#(\d+)$/;
  const VICTIM_SHARE =
    "A victim can't share a tile with a checkpoint, black, stairs, speed bump, ramp, blue or red tile or a floor transition.";
  const BLACK_CLASH = "A black tile can't be a checkpoint or stairs.";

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

  function isTileSpot(definition, kind, x, y, z) {
    const width = definition.width || 1;
    const length = definition.length || 1;
    const height = definition.height || 1;
    if (z < 0 || z >= height) return false;
    if (kind === "line") return x >= 0 && x < width && y >= 0 && y < length;
    return x % 2 === 1 && y % 2 === 1 && x > 0 && x < 2 * width && y > 0 && y < 2 * length;
  }

  function emptyMazeTile() {
    const tile = {};
    FLAGS.forEach((flag) => { tile[flag] = false; });
    tile.victims = { top: "None", right: "None", bottom: "None", left: "None" };
    tile.cognitiveTargets = { top: null, right: null, bottom: null, left: null };
    tile.changeFloorTo = null;
    return tile;
  }

  function tileOf(definition, kind, key, create) {
    const [x, y, z] = parseTile(key);
    if (!isTileSpot(definition, kind, x, y, z)) throw new PlacementError("That is not a tile of this map.");
    const normal = tileKey(x, y, z);
    if (kind === "line") return (definition.tiles || {})[normal] || null;
    if (create && !definition.cells) definition.cells = {};
    const cells = definition.cells || {};
    const cell = cells[normal];
    if (cell && cell.tile && typeof cell.tile === "object") return cell.tile;
    if (!create) return null;
    const tile = emptyMazeTile();
    cells[normal] = { isTile: true, isWall: false, tile };
    return tile;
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

  function specialActive(tile, z) {
    const floor = tile.changeFloorTo;
    return FLAGS.some((flag) => tile[flag]) || (floor !== null && floor !== undefined && floor !== z);
  }

  function hasVictim(tile) {
    return EDGES.some((edge) => (tile.victims[edge] || "None") !== "None");
  }

  function checkMazeFlag(definition, tile, flag) {
    if (definition.leagueType === "entry" && ENTRY_REFUSED.includes(flag)) {
      throw new PlacementError("Rescue Maze Entry has no ramps, stairs or blue tiles.");
    }
    if (hasVictim(tile)) throw new PlacementError(VICTIM_SHARE);
    if (flag === "black" && (tile.checkpoint || tile.steps)) throw new PlacementError(BLACK_CLASH);
    if ((flag === "checkpoint" || flag === "steps") && tile.black) throw new PlacementError(BLACK_CLASH);
  }

  function elementsAt(definition, typeId, key, edge) {
    return (definition.elements || []).filter(
      (e) => e.type === typeId && e.tile === key && (e.edge || null) === (edge || null)
    );
  }

  function nextElementId(definition, typeId, key) {
    let max = -1;
    (definition.elements || []).forEach((e) => {
      const m = ELEMENT_ID.exec(e.id);
      if (m && m[1] === typeId && m[2] === key) max = Math.max(max, parseInt(m[3], 10));
    });
    return typeId + "@" + key + "#" + (max + 1);
  }

  function onEdge(type) {
    return type.place === "edge" || type.place === "wall";
  }

  // The rings a new placement of a type with a rings attribute starts with: every ring the colour
  // worth nothing (the type's own rule), or null for a type without rings.
  function defaultRings(type) {
    const attr = (type.attributes || []).find((a) => a.kind === "rings");
    if (!attr) return null;
    const colours = attr.rings.colours;
    const zero = Object.keys(colours).find((c) => colours[c] === 0) || Object.keys(colours)[0];
    const rings = {};
    for (let n = 1; n <= (attr.rings.count || 5); n++) rings["ring" + n] = zero;
    return rings;
  }

  function place(definition, kind, type, key, edge) {
    const store = type.store;
    const name = type.name;
    if (onEdge(type)) {
      if (!EDGES.includes(edge)) throw new PlacementError("Choose a tile edge for " + name + ".");
    } else {
      edge = null;
    }
    if (store.kind === "graphics") {
      throw new PlacementError(name + " comes from the tile picture, not from a placement.");
    }
    if (store.kind === "element") {
      const tile = tileOf(definition, kind, key, false);
      if (kind === "line" && !tile) throw new PlacementError("Place a tile there first.");
      if (elementsAt(definition, type.id, key, edge).length) {
        throw new PlacementError(name + " is already placed there.");
      }
      const entry = { id: nextElementId(definition, type.id, key), type: type.id, tile: key };
      if (edge) entry.edge = edge;
      if (!definition.elements) definition.elements = [];
      definition.elements.push(entry);
      return;
    }
    const tile = tileOf(definition, kind, key, kind === "maze");
    if (!tile) throw new PlacementError("Place a tile there first.");
    const z = parseTile(key)[2];
    if (store.kind === "victim") {
      if (definition.leagueType === "entry") throw new PlacementError("Rescue Maze Entry has no victims on the map.");
      if (specialActive(tile, z)) throw new PlacementError(VICTIM_SHARE);
      if ((tile.victims[edge] || "None") !== "None") throw new PlacementError("There is already a victim on the " + edge + " edge.");
      tile.victims[edge] = type.id;
      const rings = defaultRings(type);
      if (rings) tile.cognitiveTargets[edge] = { rings };
      return;
    }
    const [parent, last] = walk(tile, store.path, true);
    if (store.kind === "count") {
      parent[last] = (parseInt(parent[last], 10) || 0) + 1;
      return;
    }
    if (parent[last]) throw new PlacementError(name + " is already placed there.");
    if (kind === "maze") checkMazeFlag(definition, tile, store.path);
    parent[last] = true;
  }

  function remove(definition, kind, type, key, edge) {
    const store = type.store;
    const name = type.name;
    edge = onEdge(type) ? edge : null;
    const nothing = () => new PlacementError("There is no " + name + " there.");
    if (store.kind === "element") {
      const found = elementsAt(definition, type.id, key, edge);
      if (!found.length) throw nothing();
      definition.elements.splice(definition.elements.indexOf(found[found.length - 1]), 1);
      return;
    }
    const tile = tileOf(definition, kind, key, false);
    if (!tile) throw nothing();
    if (store.kind === "victim") {
      if (tile.victims[edge] !== type.id) throw nothing();
      tile.victims[edge] = "None";
      tile.cognitiveTargets[edge] = null;
      return;
    }
    if (store.kind === "graphics") throw new PlacementError(name + " comes from the tile picture, not from a placement.");
    const [parent, last] = walk(tile, store.path, false);
    if (!parent[last]) throw nothing();
    parent[last] = store.kind === "count" ? parseInt(parent[last], 10) - 1 : false;
  }

  // Where `type` is placed: {tile, edge?, n, id?} in tile order (floor, then row, then column).
  function placements(definition, kind, type) {
    const store = type.store;
    if (store.kind === "element") {
      return (definition.elements || [])
        .filter((e) => e.type === type.id)
        .map((e) => Object.assign({ tile: e.tile }, e.edge ? { edge: e.edge } : {}, { n: 1, id: e.id }));
    }
    let tiles = {};
    if (kind === "line") tiles = definition.tiles || {};
    else Object.keys(definition.cells || {}).forEach((k) => { if (definition.cells[k].tile) tiles[k] = definition.cells[k].tile; });
    const keys = Object.keys(tiles).sort((a, b) => {
      const p = parseTile(a);
      const q = parseTile(b);
      return p[2] - q[2] || p[1] - q[1] || p[0] - q[0];
    });
    const found = [];
    keys.forEach((k) => {
      const tile = tiles[k];
      if (store.kind === "victim") {
        EDGES.forEach((edge) => {
          if ((tile.victims || {})[edge] === type.id) found.push({ tile: k, edge, n: 1 });
        });
        return;
      }
      const [parent, last] = walk(tile, store.path, false);
      const n = parseInt(parent[last], 10) || (parent[last] === true ? 1 : 0);
      if (n) found.push({ tile: k, n });
    });
    return found;
  }

  function count(definition, kind, type) {
    return placements(definition, kind, type).reduce((sum, p) => sum + p.n, 0);
  }

  return { PlacementError, EDGES, tileKey, parseTile, isTileSpot, place, remove, placements, count, onEdge };
});
