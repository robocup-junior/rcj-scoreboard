/*
 * Placing on a map document: walls, the start tile, floor changes, element types and elements. The
 * twin of rescue/maps/maze_placement.py (same rules, same sentences), proven on the Python's shared
 * fixture rescue/tests/fixtures/maze_placement.json. Every function edits the document in place and
 * throws a PlacementError with the sentence the editor shows.
 *
 * Beyond the twin, the editor's own edits that have no Python side because the server only ever
 * validates the result: taking tiles out of the map (holes), adding and removing a row or column,
 * turning an element on its wall or corner, and moving a block of the map (rescue_editor_selection.js).
 *
 * Browser: window.RCJEditor.place.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const PlacementError = D.PlacementError;

  // A refusal that names the element type or another thing of the map.
  function refusal(text, values) {
    return new PlacementError(interpolate(text, values, true));
  }

  function taken(key, where) {
    return refusal(
      key === "wall" ? gettext("There is already an element on the %(side)s edge.") : gettext("There is already an element on the %(side)s corner."),
      { side: D.WHERE_NAMES[where] }
    );
  }

  // --- walls ----------------------------------------------------------------------------------

  function hasWall(doc, x, y, z, side, borderIsWall = true) {
    if (D.isBorder(doc, x, y, z, side)) return borderIsWall;
    const [wx, wy, wz, wside] = D.canonicalEdge(x, y, z, side);
    return D.wallIndex(doc, wx, wy, wz, wside) >= 0;
  }

  // Set or clear the wall on the edge `side` of `tile`; whether anything changed. The outer wall
  // cannot be changed.
  function setWall(doc, tile, side, on, borderMsg = gettext("The outer wall can't be changed.")) {
    const [x, y, z] = D.spotOf(doc, tile);
    if (!D.SIDES.includes(side)) throw new PlacementError(gettext("Choose a tile edge."));
    if (D.isBorder(doc, x, y, z, side)) throw new PlacementError(borderMsg);
    if (hasWall(doc, x, y, z, side, false) === !!on) return false;
    const [wx, wy, wz, wside] = D.canonicalEdge(x, y, z, side);
    if (on) {
      doc.walls.push({ x: wx, y: wy, z: wz, side: wside });
      D.sortWalls(doc);
    } else {
      doc.walls.splice(D.wallIndex(doc, wx, wy, wz, wside), 1);
    }
    return true;
  }

  // --- types ----------------------------------------------------------------------------------

  // Embed the type in the document (the server checked it); one with the id already there is replaced
  // unless it is built in. The embedded type.
  function addType(doc, type) {
    if (type.id === D.FLOOR_CHANGE) throw refusal(gettext("%(type)s is built in and can't be changed."), { type: type.name });
    doc.types = doc.types.filter((t) => t.id !== type.id).concat([D.clone(type)]);
    return doc.types[doc.types.length - 1];
  }

  // --- elements -------------------------------------------------------------------------------

  function noEntry(type) {
    return D.effect(type, "no_entry");
  }

  // Add one placement of `typeId` on `tile` (and its `where`: the wall of a type placed on a wall, the
  // corner of one placed in a corner); the new element.
  function place(doc, typeId, tile, where) {
    const types = D.typesOf(doc);
    const type = types[typeId];
    if (!type) throw new PlacementError(gettext("That element type is not known here."));
    const name = type.name;
    const spot = D.spotOf(doc, tile);
    const k = D.whereKey(type);
    const allowed = type.placement === "wall" ? D.SIDES : type.placement === "corner" ? D.CORNERS : [];
    if (k && !allowed.includes(where)) {
      throw refusal(k === "wall" ? gettext("Choose a tile edge for %(type)s.") : gettext("Choose a tile corner for %(type)s."), { type: name });
    }
    where = k ? where : null;
    if (doc.league_type === "entry" && doc.league !== "line") {
      if (D.ENTRY_REFUSED.includes(typeId)) throw new PlacementError(gettext("Rescue Maze Entry has no ramps, stairs or blue tiles."));
      if (type.placement === "wall") throw new PlacementError(gettext("Rescue Maze Entry has no victims on the map."));
    }
    const here = D.elementsOn(doc, spot);
    if (here.some((e) => e.type === typeId && (D.whereOf(e) || null) === where)) {
      throw refusal(gettext("%(type)s is already placed there."), { type: name });
    }
    if (k) {
      if (here.some((e) => e[k] === where)) throw taken(k, where);
    } else {
      const blocking = here.filter((e) => !D.whereOf(e)).map((e) => types[e.type]);
      if (noEntry(type) && blocking.length) throw refusal(gettext("%(type)s can't share a tile with another tile type."), { type: name });
      const walled = blocking.find(noEntry);
      if (walled) throw refusal(gettext("%(type)s can't go on a %(other)s."), { type: name, other: walled.name });
    }
    const attrs = D.defaultAttrs(type);
    if (typeId === D.FLOOR_CHANGE) {
      const others = [];
      for (let f = 0; f < doc.size.floors; f += 1) if (f !== spot[2]) others.push(f);
      if (!others.length) throw new PlacementError(gettext("This map has one floor only."));
      attrs.to = others[0];
    }
    const element = { id: D.elementId(doc, typeId, spot, where), type: typeId, tile: spot };
    if (k) element[k] = where;
    element.attrs = attrs;
    if (type.role) { // a map has one of each role: this one moves it
      const same = new Set(doc.types.filter((t) => t.role === type.role).map((t) => t.id));
      doc.elements = doc.elements.filter((e) => !same.has(e.type));
    }
    doc.elements.push(element);
    return element;
  }

  // Take the placement of `typeId` off `tile` (and its wall or corner).
  function remove(doc, typeId, tile, where) {
    const type = D.typesOf(doc)[typeId] || { name: typeId, placement: "icon" };
    where = D.whereKey(type) ? where : null;
    const found = D.elementsOn(doc, tile).filter((e) => e.type === typeId && (D.whereOf(e) || null) === (where || null));
    if (!found.length) throw refusal(gettext("There is no %(type)s there."), { type: type.name });
    doc.elements.splice(doc.elements.indexOf(found[found.length - 1]), 1);
  }

  // Make `tile` lead to `floor` (null: no floor change). The same x, y on `floor` is the partner,
  // derived: nothing is stored there.
  function setFloorChange(doc, tile, floor) {
    const [x, y, z] = D.spotOf(doc, tile);
    if (floor !== null && floor !== undefined && !(floor >= 0 && floor < doc.size.floors)) throw new PlacementError(gettext("That floor is not on this map."));
    if (floor === z) throw new PlacementError(gettext("A floor change leads to another floor."));
    doc.elements = doc.elements.filter((e) => !(e.type === D.FLOOR_CHANGE && e.tile[0] === x && e.tile[1] === y && e.tile[2] === z));
    if (floor !== null && floor !== undefined) {
      doc.elements.push({ id: D.elementId(doc, D.FLOOR_CHANGE, [x, y, z], null), type: D.FLOOR_CHANGE, tile: [x, y, z], attrs: { to: floor } });
    }
  }

  // --- the editor's own edits (no Python twin) ------------------------------------------------

  // Take tiles out of the map or put them back (the border runs round them). The tile may carry
  // nothing: what stands on a tile that goes is removed with it.
  function setHole(doc, x, y, hole) {
    if (x < 0 || x >= doc.size.width || y < 0 || y >= doc.size.length) throw new PlacementError(gettext("That is not a tile of this map."));
    const there = D.isHole(doc, x, y);
    if (!!hole === there) return false;
    if (hole) {
      if (doc.holes.length + 1 >= doc.size.width * doc.size.length) throw new PlacementError(gettext("The map keeps at least one tile."));
      dropTile(doc, x, y);
      doc.holes.push([x, y]);
      doc.holes.sort((a, b) => a[1] - b[1] || a[0] - b[0]);
    } else {
      doc.holes = doc.holes.filter((h) => !(h[0] === x && h[1] === y));
    }
    return true;
  }

  // Everything that belongs to the column x, row y of every floor, taken off the document.
  function dropTile(doc, x, y) {
    const on = (t) => t[0] === x && t[1] === y;
    doc.elements = doc.elements.filter((e) => !on(e.tile));
    doc.walls = doc.walls.filter((w) => {
      const beside = w.side === "north" ? [w.x, w.y - 1] : [w.x - 1, w.y];
      return !(on([w.x, w.y]) || on(beside));
    });
    if (doc.start && on([doc.start.x, doc.start.y])) doc.start = null;
    if (doc.tiles) doc.tiles = doc.tiles.filter((t) => !(t.x === x && t.y === y));
  }

  // Move every coordinate of the document by (dx, dy): what adding a row or column on the north or
  // west side does. Element ids carry the place they were made at and stay as they are (they only
  // need to be unique).
  function shift(doc, dx, dy) {
    doc.holes = doc.holes.map((h) => [h[0] + dx, h[1] + dy]);
    doc.walls.forEach((w) => { w.x += dx; w.y += dy; });
    doc.elements.forEach((e) => { e.tile = [e.tile[0] + dx, e.tile[1] + dy, e.tile[2]]; });
    if (doc.start) { doc.start.x += dx; doc.start.y += dy; }
    if (doc.tiles) doc.tiles.forEach((t) => { t.x += dx; t.y += dy; });
  }

  function renameIds(doc) {
    const seen = new Set();
    const line = doc.league === "line";
    const counts = {};
    D.sortElements(doc).forEach((e) => {
      const where = D.whereOf(e);
      const base = e.type + "@" + e.tile.join(",") + "#";
      let id;
      if (line) {
        counts[base] = (counts[base] || 0) + 1;
        id = base + (counts[base] - 1);
      } else {
        id = base + (where || 0);
      }
      let candidate = id;
      let n = 1;
      while (seen.has(candidate)) { n += 1; candidate = id + "-" + n; }
      seen.add(candidate);
      e.id = candidate;
    });
  }

  // Add a row or column (`delta` 1) or take one off (`delta` -1) at the border `side`, on every floor.
  function resize(doc, side, delta) {
    const horizontal = side === "east" || side === "west";
    const sizeKey = horizontal ? "width" : "length";
    if (delta < 0 && doc.size[sizeKey] <= 1) throw new PlacementError(horizontal ? gettext("The map keeps at least one column.") : gettext("The map keeps at least one row."));
    if (delta > 0 && doc.size[sizeKey] >= 100) throw new PlacementError(horizontal ? gettext("A map has at most 100 columns.") : gettext("A map has at most 100 rows."));
    const [w, l] = [doc.size.width, doc.size.length];
    if (delta < 0) {
      const lane = side === "west" ? (t) => t[0] === 0 : side === "east" ? (t) => t[0] === w - 1 : side === "north" ? (t) => t[1] === 0 : (t) => t[1] === l - 1;
      for (let x = 0; x < w; x += 1) for (let y = 0; y < l; y += 1) if (lane([x, y])) dropTile(doc, x, y);
      doc.holes = doc.holes.filter((h) => !lane(h));
    }
    if (side === "west" || side === "north") {
      if (delta > 0) shift(doc, side === "west" ? 1 : 0, side === "north" ? 1 : 0);
      else shift(doc, side === "west" ? -1 : 0, side === "north" ? -1 : 0);
    }
    doc.size[sizeKey] += delta;
    renameIds(doc);
    removeStaleWalls(doc);
  }

  // A wall on an edge that is now on the border (or round a hole) is implicit: drop it.
  function removeStaleWalls(doc) {
    doc.walls = doc.walls.filter((w) => {
      if (w.x >= doc.size.width || w.y >= doc.size.length || w.x < 0 || w.y < 0) return false;
      const beside = w.side === "north" ? [w.x, w.y - 1] : [w.x - 1, w.y];
      if (beside[0] < 0 || beside[1] < 0) return false;
      return !(D.isHole(doc, w.x, w.y) || D.isHole(doc, beside[0], beside[1]));
    });
  }

  // Add a floor on top.
  function addFloor(doc) {
    if (doc.size.floors >= 10) throw new PlacementError(gettext("A map has at most 10 floors."));
    doc.size.floors += 1;
  }

  // What taking floor z off loses: the elements on it and the floor changes that lead to it (those
  // are stored on the other floor), the walls and, for Line, the placed tiles.
  function floorLoss(doc, z) {
    const gone = doc.elements.filter((e) => e.tile[2] === z || (e.type === D.FLOOR_CHANGE && e.attrs.to === z));
    return {
      tiles: new Set(gone.map((e) => e.tile.join())).size,
      walls: doc.walls.filter((w) => w.z === z).length,
      placed: doc.tiles ? doc.tiles.filter((t) => t.z === z).length : 0,
    };
  }

  // Take floor z off; what stood on it goes with it and the floors above come down one.
  function removeFloor(doc, z) {
    if (doc.size.floors <= 1) throw new PlacementError(gettext("The map keeps at least one floor."));
    if (!(z >= 0 && z < doc.size.floors)) throw new PlacementError(gettext("That floor is not on this map."));
    const down = (n) => (n > z ? n - 1 : n);
    doc.elements = doc.elements.filter((e) => e.tile[2] !== z && !(e.type === D.FLOOR_CHANGE && e.attrs.to === z));
    doc.elements.forEach((e) => {
      e.tile = [e.tile[0], e.tile[1], down(e.tile[2])];
      if (e.type === D.FLOOR_CHANGE) e.attrs.to = down(e.attrs.to);
    });
    doc.walls = doc.walls.filter((w) => w.z !== z);
    doc.walls.forEach((w) => { w.z = down(w.z); });
    if (doc.tiles) {
      doc.tiles = doc.tiles.filter((t) => t.z !== z);
      doc.tiles.forEach((t) => { t.z = down(t.z); });
    }
    if (doc.start) {
      if (doc.start.z === z) doc.start = null;
      else doc.start.z = down(doc.start.z);
    }
    doc.size.floors -= 1;
    renameIds(doc);
  }

  // Turn an element on its wall or corner (the direction is where it sits): to another wall of the
  // tile or corner. The place must be free.
  function setDirection(doc, id, where) {
    const element = doc.elements.find((e) => e.id === id);
    if (!element) throw new PlacementError(gettext("There is no such element."));
    const k = D.whereKey(D.typesOf(doc)[element.type] || {});
    if (!k) throw new PlacementError(gettext("This element has no direction."));
    if (!(k === "wall" ? D.SIDES : D.CORNERS).includes(where)) throw new PlacementError(k === "wall" ? gettext("Choose a tile edge.") : gettext("Choose a tile corner."));
    if (element[k] === where) return false;
    if (D.elementsOn(doc, element.tile).some((e) => e !== element && e[k] === where)) throw taken(k, where);
    element[k] = where;
    return true;
  }

  E.place = {
    maze: { place, remove, set_floor_change: setFloorChange, set_wall: setWall },
    refusal, hasWall, setWall, addType, place, remove, setFloorChange, setHole, dropTile, shift,
    resize, addFloor, removeFloor, floorLoss, setDirection, renameIds,
  };
})(this);
