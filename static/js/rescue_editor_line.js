/*
 * Placing on a Line map document: tiles from the tile set, turning and mirroring them, elements, the
 * start and restart tiles, and the evacuation zone's walls. The twin of rescue/maps/line_placement.py
 * (same rules, same sentences), proven on rescue/tests/fixtures/line_placement.json.
 *
 * A palette design is what the editor offers from the tile set: the design as the server reads it
 * (`edges`, `routes` and `paths` already worked out from its shapes), `id` the key the document keeps
 * it under. Placing a tile copies the design into the document, so a map file carries every design
 * its tiles use.
 *
 * Browser: window.RCJEditor.line.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;
  const PlacementError = D.PlacementError;
  const MAX_COUNT = 99;
  const MIDDLE = 150;
  const MAX_ROTATION = 270;

  function tileAt(doc, tile) {
    return doc.tiles.find((t) => t.x === tile[0] && t.y === tile[1] && t.z === tile[2]) || null;
  }

  function existing(doc, tile) {
    const found = tileAt(doc, D.spotOf(doc, tile));
    if (!found) throw new PlacementError("Place a tile there first.");
    return found;
  }

  function isZone(doc, tile) {
    const found = tileAt(doc, tile);
    return !!(found && (doc.tile_set.designs[found.design] || {}).zone);
  }

  function sortTiles(doc) {
    doc.tiles.sort((a, b) => a.z - b.z || a.y - b.y || a.x - b.x);
  }

  // --- designs --------------------------------------------------------------------------------

  const SIDE_ORDER = { north: 0, east: 1, south: 2, west: 3 };

  function byPoint(a, b) {
    return SIDE_ORDER[a.side] - SIDE_ORDER[b.side] || a.at - b.at;
  }

  // A design as the document keeps it (rescue.maps.format.canonical_design): the server has worked
  // `edges` and `routes` out of a drawing's shapes; a picture's are the middles of the sides its
  // `paths` use.
  // A shape with the colour (black, a marker's green) and width (an area's outline: none) the server
  // fills in.
  function canonicalShape(s) {
    const colour = (s.colour || (s.kind === "marker" ? "#00a551" : "#000000")).toLowerCase();
    return s.kind === "marker" ? Object.assign({}, s, { colour }) : Object.assign({}, s, { colour, width: s.width === undefined ? 0 : s.width });
  }

  function canonicalDesign(design) {
    const shapes = (design.shapes || []).map(canonicalShape);
    const kind = design.kind || (shapes.length ? "drawing" : "picture");
    const paths = {};
    Object.keys(design.paths || {}).sort().forEach((k) => { paths[k] = design.paths[k]; });
    let edges = design.edges;
    let routes = design.routes;
    if (kind === "picture") {
      const sides = new Set();
      Object.keys(paths).forEach((a) => { sides.add(a); sides.add(paths[a]); });
      edges = Array.from(sides).map((side) => ({ side, at: MIDDLE })).sort(byPoint);
      routes = Object.keys(paths)
        .map((a) => ({ enter: { side: a, at: MIDDLE }, exit: { side: paths[a], at: MIDDLE } }))
        .sort((r, s) => byPoint(r.enter, s.enter) || byPoint(r.exit, s.exit));
    }
    const links = (design.links || []).filter((l) => l.count);
    const out = {
      name: design.name || "", kind, role: design.role || "normal", image: design.image || "", shapes,
      edges: edges || [], routes: routes || [], links, paths, zone: !!design.zone, source: design.source || "",
    };
    if (design.goal) out.goal = true;
    return out;
  }

  function pruneDesigns(doc) {
    const used = new Set(doc.tiles.map((t) => t.design));
    Object.keys(doc.tile_set.designs).forEach((k) => { if (!used.has(k)) delete doc.tile_set.designs[k]; });
  }

  // A wall of the zone belongs to a zone tile: take away those that touch none any more.
  function dropOrphanWalls(doc) {
    doc.walls = doc.walls.filter((w) => {
      const beside = w.side === "north" ? [w.x, w.y - 1, w.z] : [w.x - 1, w.y, w.z];
      return isZone(doc, [w.x, w.y, w.z]) || isZone(doc, beside);
    });
  }

  // --- tiles ----------------------------------------------------------------------------------

  // Put the design `designId` of `palette` (by id) on `tile`. A tile already there is replaced and
  // keeps its turn, its mirror and what is placed on it; a new tile is neither turned nor mirrored.
  function placeTile(doc, palette, designId, tile) {
    const [x, y, z] = D.spotOf(doc, tile);
    const design = palette[designId];
    if (!design) throw new PlacementError("That tile is not in the tile set.");
    doc.tile_set.designs[designId] = canonicalDesign(design);
    const old = tileAt(doc, [x, y, z]);
    if (!old) {
      doc.tiles.push({ x, y, z, design: designId, rotation: 0, mirror: false });
      sortTiles(doc);
    } else {
      old.design = designId;
    }
    dropOrphanWalls(doc);
    pruneDesigns(doc);
    return tileAt(doc, [x, y, z]);
  }

  // Turn the tile by `quarters` quarter turns clockwise; its new rotation.
  function rotateTile(doc, tile, quarters) {
    const found = existing(doc, tile);
    found.rotation = (((found.rotation + 90 * (quarters === undefined ? 1 : quarters)) % 360) + 360) % 360;
    return found.rotation;
  }

  // Flip the tile left to right (before it is turned); whether it is mirrored now.
  function mirrorTile(doc, tile) {
    const found = existing(doc, tile);
    found.mirror = !found.mirror;
    return found.mirror;
  }

  // Take the tile off the map with what is placed on it, its start marks and the zone walls it carried.
  function removeTile(doc, tile) {
    const found = tileAt(doc, D.spotOf(doc, tile));
    if (!found) throw new PlacementError("There is no tile there.");
    const spot = [found.x, found.y, found.z];
    doc.tiles.splice(doc.tiles.indexOf(found), 1);
    doc.elements = doc.elements.filter((e) => !(e.tile[0] === spot[0] && e.tile[1] === spot[1] && e.tile[2] === spot[2]));
    ["start", "start2"].forEach((k) => {
      const mark = doc[k];
      if (mark && mark.x === spot[0] && mark.y === spot[1] && mark.z === spot[2]) doc[k] = null;
    });
    dropOrphanWalls(doc);
    pruneDesigns(doc);
  }

  // Make `tile` the start tile (`which` start) or the restart tile after the evacuation zone (start2).
  function setStart(doc, tile, which) {
    const found = existing(doc, tile);
    doc[which || "start"] = { x: found.x, y: found.y, z: found.z };
  }

  function clearStart(doc, which) {
    doc[which || "start"] = null;
  }

  // --- elements -------------------------------------------------------------------------------

  function countField(type) {
    return type.fields.find((f) => f.key === "count" && f.kind === "number") || null;
  }

  function nextId(doc, typeId, spot) {
    const base = typeId + "@" + spot[0] + "," + spot[1] + "," + spot[2] + "#";
    const used = doc.elements
      .filter((e) => e.id.startsWith(base) && /^\d+$/.test(e.id.slice(base.length)))
      .map((e) => Number(e.id.slice(base.length)));
    return base + (used.length ? Math.max(...used) + 1 : 0);
  }

  // The first wall or corner of the tile not taken by an element, for a type placed on one.
  function freePlace(doc, type, spot) {
    const list = type.placement === "wall" ? D.SIDES : type.placement === "corner" ? D.CORNERS : null;
    if (!list) return null;
    const taken = new Set(D.elementsOn(doc, spot).map((e) => D.whereOf(e)));
    return list.find((p) => !taken.has(p)) || list[0];
  }

  // Add one placement of `typeId` on the placed tile `tile`. A type with a `count` field counts up
  // (an obstacle, a speed bump); any other type is placed once.
  function placeElement(doc, typeId, tile, where) {
    const type = D.typesOf(doc)[typeId];
    if (!type) throw new PlacementError("That element type is not known here.");
    if (typeId === "start") throw new PlacementError("Set the start tile with the Tile tool.");
    const name = type.name;
    const spot = D.spotOf(doc, tile);
    existing(doc, spot);
    const found = doc.elements.filter((e) => e.type === typeId && e.tile.join() === spot.join());
    const counted = countField(type);
    if (found.length && !counted) throw new PlacementError(name + " is already placed there.");
    if (found.length) {
      const element = found[0];
      const n = element.attrs.count === undefined ? 1 : element.attrs.count;
      const top = Math.min(counted.max === undefined ? MAX_COUNT : counted.max, MAX_COUNT);
      if (n >= top) throw new PlacementError(name + " can't be placed more often on one tile.");
      element.attrs.count = n + 1;
      return element;
    }
    const id = nextId(doc, typeId, spot);
    const element = P.place(doc, typeId, spot, where || freePlace(doc, type, spot));
    element.id = id;
    return element;
  }

  // Take one placement of `typeId` off `tile` (a count goes down by one).
  function removeElement(doc, typeId, tile) {
    const type = D.typesOf(doc)[typeId] || { name: typeId, fields: [] };
    const found = doc.elements.filter((e) => e.type === typeId && e.tile.join() === tile.join());
    if (!found.length) throw new PlacementError("There is no " + type.name + " there.");
    const element = found[found.length - 1];
    const n = element.attrs.count === undefined ? 1 : element.attrs.count;
    if (countField(type) && Number.isInteger(n) && n > 1) element.attrs.count = n - 1;
    else doc.elements.splice(doc.elements.indexOf(element), 1);
  }

  // --- the evacuation zone's walls ------------------------------------------------------------

  // Whether a wall is drawn on the edge (the field's border is no wall of a Line map).
  function hasWall(doc, x, y, z, side) {
    if (D.isBorder(doc, x, y, z, side)) return false;
    const [wx, wy, wz, wside] = D.canonicalEdge(x, y, z, side);
    return D.wallIndex(doc, wx, wy, wz, wside) >= 0;
  }

  // Set or clear the wall on the edge `side` of `tile`; whether anything changed. A wall goes only on
  // an edge that touches an evacuation-zone tile.
  function setWall(doc, tile, side, on) {
    const [x, y, z] = D.spotOf(doc, tile);
    if (!D.SIDES.includes(side)) throw new PlacementError("Choose a tile edge.");
    if (D.isBorder(doc, x, y, z, side)) throw new PlacementError("The outer edge of the map can't have a wall.");
    if (hasWall(doc, x, y, z, side) === !!on) return false;
    const [wx, wy, wz, wside] = D.canonicalEdge(x, y, z, side);
    if (on) {
      const [dx, dy] = D.DELTA[side];
      if (!(isZone(doc, [x, y, z]) || isZone(doc, [x + dx, y + dy, z]))) {
        throw new PlacementError("A wall can only go on an edge that touches the evacuation zone.");
      }
      doc.walls.push({ x: wx, y: wy, z: wz, side: wside });
      D.sortWalls(doc);
    } else {
      doc.walls.splice(D.wallIndex(doc, wx, wy, wz, wside), 1);
    }
    return true;
  }

  E.line = {
    ops: {
      place_tile: (doc, palette, ...a) => placeTile(doc, palette, ...a),
      rotate_tile: rotateTile, remove_tile: removeTile, set_start: setStart, clear_start: clearStart,
      mirror_tile: mirrorTile, place_element: placeElement, remove_element: removeElement, set_wall: setWall,
    },
    tileAt, isZone, canonicalDesign, placeTile, rotateTile, mirrorTile, removeTile, setStart, clearStart,
    placeElement, removeElement, hasWall, setWall, dropOrphanWalls, pruneDesigns, MAX_ROTATION,
  };
})(this);
