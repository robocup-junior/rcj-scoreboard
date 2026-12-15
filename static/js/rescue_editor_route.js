/*
 * The route of a Rescue Line map, live: the twin of rescue/maps/line_route.py (the `Course` and the
 * walk), of rescue/maps/line_zone.py (the evacuation zone: walls plus an entrance and an exit, never
 * tiles; elements of types with the `zone_entrance` and `zone_exit` effects, D101) and of the edge-point maths of rescue/maps/tile_library/connections.py (`turn_point`,
 * `neighbours_match`). Proven on the Python's fixtures: rescue/tests/fixtures/line_route.json (the
 * walk), line_zone.json (the zone's tiles) and line_neighbours.json (the neighbour check).
 *
 * A design carries `edges` (where its line meets the tile's edges, in mm along the side) and `routes`
 * (`[{enter, exit}]`: the way a robot goes through it, an intersection's exit decided by its green
 * markers), both worked out by the server from the shapes and stored in the map file. Here a tile as
 * placed turns them (mirror left to right first, then turn clockwise), and the walk follows the
 * points: it enters a tile at a point, leaves by the point the design joins it to, and meets the next
 * tile at the same point.
 *
 * Browser: window.RCJEditor.route.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;

  const SIZE = 300;
  const MATCH_MM = 1.0;
  const SIDES = D.SIDES;
  const STEP = D.DELTA;
  const SIDE_ORDER = { north: 0, east: 1, south: 2, west: 3 };
  const BEGIN = { side: null, at: 0 };
  const ENTRANCE = "zone_entrance";
  const EXIT = "zone_exit";

  // --- the evacuation zone (rescue/maps/line_zone.py) -----------------------------------------

  // The placements of types with the effect `name`, in tile order (floor, row, column).
  function marks(doc, name) {
    if (doc.league !== "line") return [];
    const types = D.typesOf(doc);
    return doc.elements.filter((e) => D.effect(types[e.type], name)).sort((a, b) =>
      a.tile[2] - b.tile[2] || a.tile[1] - b.tile[1] || a.tile[0] - b.tile[0] || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  }

  function isMark(type) {
    return D.effect(type, ENTRANCE) || D.effect(type, EXIT);
  }

  // Whether the zone has an exit gap: the map's types hold a zone exit and it is not an Entry map (D104).
  function expectsExit(doc) {
    return doc.league_type !== "entry" && doc.types.some((t) => D.effect(t, EXIT));
  }

  // The tiles ("x,y,z") of the zone: the flood from the tile across the first entrance's edge over the
  // grid (both markers sit on the tile before the zone), stopped by the drawn walls, the holes and the
  // gaps (the edges the entrance and the exit sit on).
  function zoneTiles(doc) {
    const entrances = marks(doc, ENTRANCE);
    if (!entrances.length) return new Set();
    const exits = marks(doc, EXIT);
    const edge = (e) => D.canonicalEdge(e.tile[0], e.tile[1], e.tile[2], e.wall).join(",");
    const shut = new Set([edge(entrances[0])].concat(exits.length ? [edge(exits[0])] : []));
    const walls = new Set(doc.walls.map((w) => [w.x, w.y, w.z, w.side].join(",")));
    const holes = D.holeSet(doc);
    const [ex, ey, ez] = entrances[0].tile;
    const [fx, fy] = D.DELTA[entrances[0].wall];
    const first = [ex + fx, ey + fy, ez];
    if (first[0] < 0 || first[0] >= doc.size.width || first[1] < 0 || first[1] >= doc.size.length || holes.has(first[0] + "," + first[1])) return new Set();
    const seen = new Set([D.key(first[0], first[1], first[2])]);
    const stack = [first.slice()];
    while (stack.length) {
      const [x, y, z] = stack.pop();
      D.SIDES.forEach((side) => {
        const [dx, dy] = D.DELTA[side];
        const nx = x + dx;
        const ny = y + dy;
        if (nx < 0 || nx >= doc.size.width || ny < 0 || ny >= doc.size.length || holes.has(nx + "," + ny)) return;
        const k = D.key(nx, ny, z);
        if (seen.has(k)) return;
        const e = D.canonicalEdge(x, y, z, side).join(",");
        if (walls.has(e) || shut.has(e)) return;
        seen.add(k);
        stack.push([nx, ny, z]);
      });
    }
    return seen;
  }

  function opposite(side) {
    return SIDES[(SIDES.indexOf(side) + 2) % 4];
  }

  function num(v) {
    return Math.round(v * 100) / 100;
  }

  function point(side, at) {
    return { side, at: num(at) };
  }

  // The point after mirroring left to right (if `mirror`) and turning clockwise by `rotation` degrees.
  function turnPoint(p, rotation, mirror) {
    let side = p.side;
    let at = p.at;
    if (mirror) {
      const was = side;
      at = was === "north" || was === "south" ? SIZE - at : at;
      side = was === "east" ? "west" : was === "west" ? "east" : was;
    }
    const next = { north: "east", east: "south", south: "west", west: "north" };
    for (let i = 0; i < rotation / 90; i += 1) {
      const was = side;
      at = was === "north" || was === "south" ? at : SIZE - at;
      side = next[was];
    }
    return point(side, at);
  }

  function byPoint(a, b) {
    return SIDE_ORDER[a.side] - SIDE_ORDER[b.side] || a.at - b.at;
  }

  // The edge points of `design` placed with `rotation` and `mirror`, sorted, each only once.
  function turned(design, rotation, mirror) {
    const seen = new Map();
    (design.edges || []).forEach((p) => {
      const t = turnPoint(p, rotation, mirror);
      seen.set(t.side + "/" + t.at, t);
    });
    return Array.from(seen.values()).sort(byPoint);
  }

  function turnedRoutes(design, rotation, mirror) {
    return (design.routes || []).map((r) => ({ enter: turnPoint(r.enter, rotation, mirror), exit: turnPoint(r.exit, rotation, mirror) }));
  }

  // Whether tile B, which lies on the `direction` side of tile A, has its edge points on the touching
  // side where A has its own, within MATCH_MM; two sides with no point match.
  function neighboursMatch(a, rotationA, mirrorA, b, rotationB, mirrorB, direction) {
    const mine = turned(a, rotationA, mirrorA).filter((p) => p.side === direction).map((p) => p.at);
    const theirs = turned(b, rotationB, mirrorB).filter((p) => p.side === opposite(direction)).map((p) => p.at);
    return mine.length === theirs.length && mine.every((v, i) => Math.abs(v - theirs[i]) <= MATCH_MM);
  }

  function same(a, b) {
    return a.side === b.side && Math.abs(a.at - b.at) <= MATCH_MM;
  }

  function across(p) {
    return { side: opposite(p.side), at: p.at };
  }

  function keyOf(p) {
    return p === null ? "-" : p.side + "/" + Math.round(p.at);
  }

  function isGoal(design) {
    return design.role === "end";
  }

  // A design with the edge points and routes the walk reads: a picture's are the middles of the sides
  // its `paths` use; a drawing's come from the server with the design (it analyses the shapes).
  function normalized(design) {
    if (design.routes && design.edges) return design;
    const paths = design.paths || {};
    const sides = new Set();
    Object.keys(paths).forEach((a) => { sides.add(a); sides.add(paths[a]); });
    return Object.assign({}, design, {
      edges: design.edges || Array.from(sides).map((side) => point(side, 150)).sort(byPoint),
      routes: design.routes || Object.keys(paths).map((a) => ({ enter: point(a, 150), exit: point(paths[a], 150) })),
    });
  }

  // The tiles of one map by place, with what the walk asks of them.
  class Course {
    constructor(doc) {
      this.designs = {};
      Object.keys(doc.tile_set.designs).forEach((k) => { this.designs[k] = normalized(doc.tile_set.designs[k]); });
      this.tiles = new Map(doc.tiles.map((t) => [D.key(t.x, t.y, t.z), t]));
      this.floors = D.floorLinks(doc);
      this.types = D.typesOf(doc);
      this.zoneTiles = zoneTiles(doc);
      this.placed = new Map();
      this.ends = new Set();
      doc.elements.forEach((e) => {
        const place = e.tile.join(",");
        if (D.effect(this.types[e.type], "ends_stretch")) this.ends.add(place);
        else if (e.type !== D.FLOOR_CHANGE) {
          const counts = this.placed.get(place) || new Map();
          const n = e.attrs.count;
          counts.set(e.type, (counts.get(e.type) || 0) + Math.max(Number.isInteger(n) ? n : 1, 1));
          this.placed.set(place, counts);
        }
      });
      this._routes = new Map();
      this._edges = new Map();
    }

    design(tile) {
      return this.designs[tile.design];
    }

    zone(place) {
      return this.zoneTiles.has(place);
    }

    routes(tile) {
      const k = tile.design + "/" + tile.rotation + "/" + tile.mirror;
      if (!this._routes.has(k)) this._routes.set(k, turnedRoutes(this.design(tile), tile.rotation, tile.mirror));
      return this._routes.get(k);
    }

    edgePoints(tile) {
      const k = tile.design + "/" + tile.rotation + "/" + tile.mirror;
      if (!this._edges.has(k)) this._edges.set(k, turned(this.design(tile), tile.rotation, tile.mirror));
      return this._edges.get(k);
    }

    // The point a robot that came in at `enter` goes out by (null: the line does not join it).
    leave(tile, enter) {
      if (enter === BEGIN) {
        const points = this.edgePoints(tile);
        return points.length === 1 ? points[0] : null;
      }
      const found = this.routes(tile).find((r) => same(r.enter, enter));
      return found ? found.exit : null;
    }

    beyond(tile, side) {
      const [dx, dy] = STEP[side];
      const place = D.key(tile.x, tile.y, tile.z);
      return D.key(tile.x + dx, tile.y + dy, this.floors.has(place) ? this.floors.get(place) : tile.z);
    }

    accepts(place, enter) {
      if (this.zoneTiles.has(place)) return true;
      const tile = this.tiles.get(place);
      if (!tile) return false;
      const design = this.design(tile);
      if (design.role === "end") return this.edgePoints(tile).some((p) => same(p, enter));
      return this.leave(tile, enter) !== null;
    }

    startEntry(tile) {
      if (this.design(tile).role === "start") return this.leave(tile, BEGIN) ? BEGIN : null;
      let found = null;
      this.routes(tile).forEach((r) => {
        if (this.accepts(this.beyond(tile, r.exit.side), across(r.exit))) found = r.enter;
      });
      const routes = this.routes(tile);
      if (found === null && routes.length) found = routes[0].enter;
      return found;
    }

    // Where the line begins again on the exit tile: a start-role tile begins inside itself; any other
    // is entered by the route that comes in by the exit's `door` side, else the first route in side
    // order north, east, south, west.
    restartEntry(tile, door) {
      if (this.design(tile).role === "start") return this.leave(tile, BEGIN) ? BEGIN : null;
      const routes = this.routes(tile).slice().sort((a, b) => SIDE_ORDER[a.enter.side] - SIDE_ORDER[b.enter.side]);
      const found = routes.find((r) => r.enter.side === door) || routes[0];
      return found ? found.enter : null;
    }

    // The tiles whose edge points meet this tile's (same point on the touching edge).
    neighbours(place) {
      const tile = this.tiles.get(place);
      const found = [];
      this.edgePoints(tile).forEach((p) => {
        const other = this.beyond(tile, p.side);
        const neighbour = this.tiles.get(other);
        if (neighbour && this.edgePoints(neighbour).some((q) => same(q, across(p)))) found.push(other);
      });
      return found;
    }

    items(tile) {
      const place = D.key(tile.x, tile.y, tile.z);
      const out = [];
      Array.from(this.placed.get(place) || []).sort((a, b) => (a[0] < b[0] ? -1 : 1)).forEach(([type, count]) => {
        if (count > 0) out.push({ type, input: ((this.types[type] || {}).link || {}).input || null, count });
      });
      (this.design(tile).links || []).slice().sort((a, b) => (a.input < b.input ? -1 : 1)).forEach((link) => {
        out.push({ type: null, input: link.input, count: link.count });
      });
      return out;
    }

    passage(n, tile, enter, out) {
      return {
        n, tile: [tile.x, tile.y, tile.z], enter: enter.side, exit: out ? out.side : null,
        elements: this.items(tile), checkpoint: false, zone: false,
      };
    }
  }

  // The route of a Line map document: {end, passages} (see rescue/maps/line_route.py).
  function route(doc) {
    const course = new Course(doc);
    const passages = [];
    const start = doc.start;
    let tile = start ? course.tiles.get(D.key(start.x, start.y, start.z)) || null : null;
    let enter = tile ? course.startEntry(tile) : null;
    // Entry (D104): the run ends in the zone, the line never begins again.
    const exits = course.zoneTiles.size && expectsExit(doc) ? marks(doc, EXIT) : [];
    const restart = exits.length ? course.tiles.get(D.key(...exits[0].tile)) || null : null;
    const reached = new Set();
    const seen = new Set();
    let restarted = false;
    let end = "none";
    while (tile && enter) {
      const place = D.key(tile.x, tile.y, tile.z);
      const mark = place + "|" + keyOf(enter) + "|" + restarted;
      if (seen.has(mark)) { end = "loop"; break; }
      seen.add(mark);
      const out = course.leave(tile, enter);
      const passage = course.passage(passages.length, tile, enter, out);
      passage.checkpoint = course.ends.has(place) && !reached.has(place);
      reached.add(place);
      passages.push(passage);
      if (isGoal(course.design(tile))) { end = "goal"; break; }
      if (!out) { end = "left"; break; }
      const beyond = course.beyond(tile, out.side);
      if (course.zone(beyond)) {
        passage.zone = true;
        enter = restart && !restarted ? course.restartEntry(restart, exits[0].wall) : null;
        end = "zone";
        tile = restart;
        restarted = true;
        continue;
      }
      if (!course.tiles.has(beyond) || !course.accepts(beyond, across(out))) { end = "left"; break; }
      tile = course.tiles.get(beyond);
      enter = across(out);
    }
    return { end, passages };
  }

  // The direction number of each passage: the n-th distinct (enter, exit) the route has driven over
  // its tile, counting from 0.
  function directions(passages) {
    const seen = new Map();
    return passages.map((p) => {
      const k = p.tile.join(",");
      const known = seen.get(k) || new Map();
      seen.set(k, known);
      const d = p.enter + ">" + p.exit;
      if (!known.has(d)) known.set(d, known.size);
      return known.get(d);
    });
  }

  // The placed tiles that sit beside another whose edge points do not meet theirs: [{tile, side}] for
  // each tile edge where the two tiles are placed and either has a point, but the points differ.
  function mismatches(doc) {
    const tiles = new Map(doc.tiles.map((t) => [D.key(t.x, t.y, t.z), t]));
    const designs = doc.tile_set.designs;
    const zone = zoneTiles(doc);
    const found = [];
    doc.tiles.forEach((t) => {
      ["east", "south"].forEach((side) => {
        const [dx, dy] = STEP[side];
        const other = tiles.get(D.key(t.x + dx, t.y + dy, t.z));
        if (!other || zone.has(D.key(t.x, t.y, t.z)) || zone.has(D.key(other.x, other.y, other.z))) return;
        if (!neighboursMatch(designs[t.design], t.rotation, t.mirror, designs[other.design], other.rotation, other.mirror, side)) {
          found.push({ tile: [t.x, t.y, t.z], other: [other.x, other.y, other.z], side });
        }
      });
    });
    return found;
  }

  E.route = { turnPoint, turned, turnedRoutes, neighboursMatch, Course, route, directions, mismatches, isGoal, marks, zoneTiles };
})(this);
