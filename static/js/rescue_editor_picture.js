/*
 * The picture of one floor of a map document, as SVG nodes: the tiles that exist and their fills, the
 * Line tile designs, the grid, the walls, the elements and the route's numbers. The map editor's view
 * (rescue_editor_view.js) draws these into its layers and the judge screen's map (judge/map_view.js)
 * takes them as one <svg>, so both show the same map. Tiles are 100 units square. A removed tile (a
 * hole) draws nothing.
 *
 * Needs rescue_editor_doc.js, rescue_editor_route.js, rescue_tile_geom.js, rescue_editor_draw.js
 * and rescue_cognitive_rings.js. Browser: window.RCJEditor.picture.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const S = E.draw.svg;
  const T = 100;
  const WALL = 8;
  const CORNER_AT = { ne: [78, 22], se: [78, 78], sw: [22, 78], nw: [22, 22] };
  const WALL_AT = { north: [50, 19], east: [81, 50], south: [50, 81], west: [19, 50] };

  function tileRect(parent, x, y, attrs) {
    return S("rect", Object.assign({ x: x * T, y: y * T, width: T, height: T }, attrs), parent);
  }

  function wallEnds(w) {
    return w.side === "north" ? [w.x * T, w.y * T, (w.x + 1) * T, w.y * T] : [w.x * T, w.y * T, w.x * T, (w.y + 1) * T];
  }

  function base(layer, grid, doc) {
    const holes = D.holeSet(doc);
    let tiles = "";
    for (let y = 0; y < doc.size.length; y += 1) {
      for (let x = 0; x < doc.size.width; x += 1) {
        if (holes.has(x + "," + y)) continue;
        tiles += "M" + x * T + " " + y * T + "h" + T + "v" + T + "h" + -T + "z";
      }
    }
    S("path", { d: tiles, fill: "#fff" }, layer);
    S("path", { d: tiles, fill: "none", stroke: "#cbd5e1", "stroke-width": 1, "vector-effect": "non-scaling-stroke" }, grid);
  }

  function fills(layer, doc, floor) {
    const types = D.typesOf(doc);
    if (doc.start && doc.start.z === floor) {
      const colour = "#0e7490"; // the Line start mark (the Maze start is an element, drawn as a fill)
      tileRect(layer, doc.start.x, doc.start.y, { fill: colour, opacity: 0.22, class: "med-start", "data-x": doc.start.x, "data-y": doc.start.y });
      S("text", { x: doc.start.x * T + 8, y: doc.start.y * T + 20, "font-size": 15, "font-weight": 800, fill: colour }, layer, "S");
    }
    if (doc.league === "line") {
      // the evacuation zone, worked out from its walls and doors: a light tint, never a tile
      E.route.zoneTiles(doc).forEach((k) => {
        const [x, y, z] = D.parseKey(k);
        if (z === floor) tileRect(layer, x, y, { fill: "#dc2626", opacity: 0.08, class: "med-zone", "data-x": x, "data-y": y });
      });
    }
    doc.elements.forEach((e) => {
      const t = types[e.type];
      if (!t || t.placement !== "fill" || e.tile[2] !== floor) return;
      const covers = D.effect(t, "no_entry");
      const g = S("g", { class: "med-fill", "data-id": e.id, "data-type": t.id, "data-x": e.tile[0], "data-y": e.tile[1] }, layer);
      tileRect(g, e.tile[0], e.tile[1], { fill: t.colour, opacity: covers ? 1 : 0.55 });
      if (t.icon) {
        const ic = E.draw.icon(t, 20, covers ? "#fff" : t.colour);
        ic.setAttribute("transform", "translate(" + (e.tile[0] * T + 50) + " " + (e.tile[1] * T + 50) + ")");
        g.appendChild(ic);
      } else if (!covers) {
        S("text", { x: e.tile[0] * T + 50, y: e.tile[1] * T + 56, "text-anchor": "middle", "font-size": 18, "font-weight": 700, fill: "#fff", stroke: t.colour, "stroke-width": 0.5 }, g, E.draw.initials(t.name));
      }
    });
  }

  function designs(layer, doc, floor) {
    if (doc.league !== "line") return;
    doc.tiles.forEach((t) => {
      if (t.z !== floor) return;
      const d = doc.tile_set.designs[t.design];
      if (!d) return;
      const g = S("g", { class: "med-tile", "data-x": t.x, "data-y": t.y, transform: E.draw.placement(t.x * T, t.y * T, T, t.rotation, t.mirror) }, layer);
      g.appendChild(E.draw.design(d));
      if (d.role !== "normal" && d.role) {
        S("rect", { x: 4, y: 4, width: 292, height: 292, fill: "none", stroke: d.role === "start" ? "#0e7490" : "#b91c1c", "stroke-width": 8, "stroke-dasharray": "24 14" }, g);
      }
    });
  }

  // `border`: draw every tile edge that has no tile beside it (the field's end).
  function walls(layer, doc, floor, border) {
    const maze = doc.league === "maze";
    const holes = D.holeSet(doc);
    if (border) {
      let path = "";
      for (let y = 0; y < doc.size.length; y += 1) {
        for (let x = 0; x < doc.size.width; x += 1) {
          if (holes.has(x + "," + y)) continue;
          D.SIDES.forEach((side) => {
            if (!D.isBorder(doc, x, y, floor, side)) return;
            const [ex, ey] = { north: [x, y], south: [x, y + 1], west: [x, y], east: [x + 1, y] }[side];
            path += side === "north" || side === "south" ? "M" + ex * T + " " + ey * T + "h" + T : "M" + ex * T + " " + ey * T + "v" + T;
          });
        }
      }
      S("path", { d: path, class: "med-border", fill: "none", stroke: maze ? "#0f172a" : "#94a3b8", "stroke-width": maze ? WALL : 3, "stroke-linecap": "square" }, layer);
    }
    doc.walls.forEach((w) => {
      if (w.z !== floor) return;
      const [x1, y1, x2, y2] = wallEnds(w);
      S("line", { x1, y1, x2, y2, class: "med-wall", "data-x": w.x, "data-y": w.y, "data-side": w.side, stroke: "#0f172a", "stroke-width": WALL, "stroke-linecap": "square" }, layer);
    });
  }

  // Where the glyph of each element sits on its tile, and how large it is.
  function layout(doc, floor) {
    const types = D.typesOf(doc);
    const crowd = new Map();
    const out = [];
    doc.elements.forEach((e) => {
      if (e.tile[2] !== floor) return;
      const t = types[e.type];
      if (!t) return;
      let cx;
      let cy;
      let r;
      if (t.placement === "wall") {
        [cx, cy] = WALL_AT[e.wall];
        r = 15;
      } else if (t.placement === "corner") {
        [cx, cy] = CORNER_AT[e.corner];
        r = 13;
      } else {
        const k = e.tile.join(",");
        crowd.set(k, (crowd.get(k) || 0) + 1);
        cx = 50;
        cy = 50;
        r = 18;
      }
      out.push({ id: e.id, element: e, type: t, cx: e.tile[0] * T + cx, cy: e.tile[1] * T + cy, r, key: e.tile.join(",") });
    });
    // Icons and fills share the middle of a tile: spread them side by side.
    const seen = new Map();
    out.forEach((g) => {
      if (g.type.placement !== "icon" && g.type.placement !== "fill") return;
      const n = crowd.get(g.key);
      const i = seen.get(g.key) || 0;
      seen.set(g.key, i + 1);
      if (n > 1) {
        g.cx += (i - (n - 1) / 2) * 30;
        g.r = n > 3 ? 11 : 14;
      }
    });
    // A fill has no glyph of its own to grab but its label; it is taken by the select tool via the tile.
    return out.filter((g) => g.type.placement !== "fill");
  }

  // The state a glyph shows: a cognitive target's is worked out from its rings, never read.
  function stateOf(type, e) {
    const rf = E.draw.ringsField(type);
    if (rf) return root.RCJRings.state(e.attrs[rf.key], rf.rings);
    return e.attrs.state;
  }

  // The `glyphs` of layout(), and the partners of the floor changes that lead to this floor (returned).
  function elements(layer, doc, floor, glyphs) {
    glyphs.forEach((g) => {
      const e = g.element;
      const node = S("g", { class: "med-el", "data-id": e.id, "data-type": e.type, "data-x": e.tile[0], "data-y": e.tile[1], transform: "translate(" + g.cx + " " + g.cy + ")" }, layer);
      node.style.pointerEvents = "none";
      node.appendChild(E.draw.glyph(g.type, e, g.r, stateOf(g.type, e)));
      if (g.type.id === D.FLOOR_CHANGE) {
        S("text", { y: g.r + 12, "text-anchor": "middle", "font-size": 12, "font-weight": 700, fill: g.type.colour }, node, "↕ " + (e.attrs.to + 1));
      }
      g.type.fields.forEach((f, i) => {
        if (f.show_on_map && e.attrs[f.key] !== undefined && e.attrs[f.key] !== "") {
          S("text", { y: g.r + 11 + i * 10, "text-anchor": "middle", "font-size": 9, "font-weight": 600, fill: "#111827", stroke: "#fff", "stroke-width": 2.4, "paint-order": "stroke" }, node, String(e.attrs[f.key]));
        }
      });
    });
    // The partner of a floor change: the same place on the target floor, derived, never stored.
    const partners = [];
    D.partners(doc).forEach((p) => {
      if (p.tile[2] !== floor) return;
      const cx = p.tile[0] * T + 50;
      const cy = p.tile[1] * T + 50;
      partners.push({ id: p.source.id, cx, cy, r: 18, from: p.back });
      const g = S("g", { class: "med-partner", "data-source": p.source.id, transform: "translate(" + cx + " " + cy + ")" }, layer);
      S("circle", { r: 18, fill: "#fff", stroke: "#7c3aed", "stroke-width": 2, "stroke-dasharray": "4 4", opacity: 0.85 }, g);
      S("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": 13, "font-weight": 700, fill: "#7c3aed" }, g, "↕ " + (p.back + 1));
      g.style.pointerEvents = "none";
    });
    return partners;
  }

  // The number of each pass of the Line route, at the bottom of its tile (`route`: E.route.route(doc)).
  function badges(layer, route, floor) {
    const per = new Map();
    route.passages.forEach((p) => {
      if (p.tile[2] !== floor) return;
      const k = p.tile.join(",");
      (per.get(k) || per.set(k, []).get(k)).push(p);
    });
    per.forEach((list, k) => {
      const [x, y] = k.split(",").map(Number);
      list.forEach((p, i) => {
        const g = S("g", { class: "med-badge", "data-n": p.n + 1, transform: "translate(" + (x * T + 14 + i * 22) + " " + (y * T + 86) + ")" }, layer);
        S("circle", { r: 10, fill: p.checkpoint ? "#15803d" : "#0f172a" }, g);
        S("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": 10, "font-weight": 700, fill: "#fff" }, g, String(p.n + 1));
      });
    });
  }

  // One floor as an <svg> for a viewer (the judge screen), with half a wall round the grid. A Line map
  // has no line at the field's end: it has no walls there. A Maze map's end is a wall, drawn as the editor does.
  function picture(doc, floor) {
    const pad = WALL / 2;
    const node = S("svg", { viewBox: -pad + " " + -pad + " " + (doc.size.width * T + WALL) + " " + (doc.size.length * T + WALL) });
    // the layers of the editor's view, bottom to top
    const layer = (name) => S("g", { class: "med-layer-" + name }, node);
    const ground = layer("base");
    const filled = layer("fills");
    const drawn = layer("designs");
    base(ground, layer("grid"), doc);
    fills(filled, doc, floor);
    designs(drawn, doc, floor);
    walls(layer("walls"), doc, floor, doc.league === "maze");
    elements(layer("elements"), doc, floor, layout(doc, floor));
    if (doc.league === "line") badges(layer("badges"), E.route.route(doc), floor);
    return node;
  }

  E.picture = { T, WALL, WALL_AT, CORNER_AT, wallEnds, tileRect, base, fills, designs, walls, layout, elements, badges, picture };
})(this);
