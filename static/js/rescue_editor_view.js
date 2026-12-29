/*
 * The map on the screen: one SVG, tiles 100 units square, walls and elements drawn on them, with zoom
 * (wheel, pinch, the buttons), pan (the Hand tool, space-drag, middle button) and fit. It draws what
 * the document and the editor's state say and answers where a pointer is (which tile, which edge, which
 * element); what a click does is the tools' (rescue_editor_tools.js).
 *
 * Layers, bottom to top: the tiles and their fills, the Line tile designs, the Maze overlay (floating
 * and unreachable tiles), the grid, the walls, the elements, the route's numbers, the marks the checks
 * put on bad elements, and the interaction layer (the hover outline, the selection, the dial).
 *
 * Browser: window.RCJEditor.view.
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
  const DIAL_ANGLE = { north: -90, east: 0, south: 90, west: 180, ne: -45, se: 45, sw: 135, nw: 225 };
  const MIN_SCALE = 0.12;
  const MAX_SCALE = 9;

  function mount(ed, host) {
    const svg = S("svg", { class: "med-svg", tabindex: "0", role: "application", "aria-label": gettext("The map. Arrow keys move the cursor, Enter uses the tool.") });
    host.prepend(svg);
    const defs = S("defs", {}, svg);
    const hatch = S("pattern", { id: "med-hatch", width: 9, height: 9, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
    S("rect", { width: 9, height: 9, fill: "rgba(15,23,42,.06)" }, hatch);
    S("line", { x1: 0, y1: 0, x2: 0, y2: 9, stroke: "rgba(15,23,42,.45)", "stroke-width": 3 }, hatch);
    const world = S("g", { class: "med-world" }, svg);
    const layer = {};
    ["base", "fills", "designs", "overlay", "grid", "walls", "elements", "badges", "marks", "interaction"].forEach((n) => {
      layer[n] = S("g", { class: "med-layer med-layer-" + n }, world);
    });
    layer.base.style.pointerEvents = "none";
    layer.fills.style.pointerEvents = "none";
    layer.designs.style.pointerEvents = "none";
    layer.overlay.style.pointerEvents = "none";
    layer.grid.style.pointerEvents = "none";
    layer.walls.style.pointerEvents = "none";
    layer.badges.style.pointerEvents = "none";
    layer.marks.style.pointerEvents = "none";

    const view = {
      svg, scale: 1, ox: 24, oy: 24, overlay: true, hover: null, ghost: null, glyphs: [], cursor: null,
      shapeGuides: false, partners: [],
    };
    let queued = false;

    // --- coordinates ---------------------------------------------------------------------------

    function apply() {
      world.setAttribute("transform", "translate(" + view.ox + " " + view.oy + ") scale(" + view.scale + ")");
      ed.emit("view");
    }

    view.toWorld = (ev) => {
      const r = svg.getBoundingClientRect();
      return { x: (ev.clientX - r.left - view.ox) / view.scale, y: (ev.clientY - r.top - view.oy) / view.scale };
    };

    // The page pixel of a place on the map, in tile units (3.5 is the middle of the fourth tile).
    view.clientAt = (tx, ty) => {
      const r = svg.getBoundingClientRect();
      return { x: r.left + view.ox + tx * T * view.scale, y: r.top + view.oy + ty * T * view.scale };
    };

    view.zoomBy = (factor, cx, cy) => {
      const r = svg.getBoundingClientRect();
      const px = cx === undefined ? r.width / 2 : cx;
      const py = cy === undefined ? r.height / 2 : cy;
      const next = Math.max(MIN_SCALE, Math.min(MAX_SCALE, view.scale * factor));
      const k = next / view.scale;
      view.ox = px - (px - view.ox) * k;
      view.oy = py - (py - view.oy) * k;
      view.scale = next;
      apply();
    };

    view.panBy = (dx, dy) => {
      view.ox += dx;
      view.oy += dy;
      apply();
    };

    view.fit = () => {
      const r = svg.getBoundingClientRect();
      const w = ed.doc.size.width * T;
      const l = ed.doc.size.length * T;
      const pad = 28;
      if (!r.width || !r.height) return;
      view.scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, Math.min((r.width - 2 * pad) / w, (r.height - 2 * pad) / l)));
      view.ox = (r.width - w * view.scale) / 2;
      view.oy = (r.height - l * view.scale) / 2;
      apply();
    };

    // --- where is the pointer ------------------------------------------------------------------

    // Everything under a page point: the tile (tile and hole both; null outside the map), the place
    // in it, the nearest tile edge, the nearest vertex, the element (by its glyph), the rim.
    view.pick = (ev) => {
      const w = view.toWorld(ev);
      const doc = ed.doc;
      const tx = w.x / T;
      const ty = w.y / T;
      const x = Math.floor(tx);
      const y = Math.floor(ty);
      const onMap = x >= 0 && x < doc.size.width && y >= 0 && y < doc.size.length;
      const fx = tx - x;
      const fy = ty - y;
      const out = { world: w, tx, ty, tile: onMap ? [x, y, ed.floor] : null, fx, fy, hole: onMap && D.isHole(doc, x, y) };
      const dists = { north: fy, south: 1 - fy, west: fx, east: 1 - fx };
      out.side = Object.keys(dists).reduce((a, b) => (dists[b] < dists[a] ? b : a));
      out.corner = (fy < 0.5 ? "n" : "s") + (fx < 0.5 ? "w" : "e");
      out.vertex = [Math.round(tx), Math.round(ty)];
      // The nearest unit edge of the grid: horizontal (on a grid line y) or vertical.
      const gy = Math.round(ty);
      const gx = Math.round(tx);
      const cx = Math.max(0, Math.min(doc.size.width - 1, x));
      const cy = Math.max(0, Math.min(doc.size.length - 1, y));
      const dh = Math.abs(ty - gy);
      const dv = Math.abs(tx - gx);
      if (dh <= dv) {
        out.edge =
          gy < 0 || gy > doc.size.length
            ? null
            : gy < doc.size.length
              ? { x: cx, y: gy, side: "north", dist: dh }
              : { x: cx, y: doc.size.length - 1, side: "south", dist: dh };
      } else {
        out.edge =
          gx < 0 || gx > doc.size.width
            ? null
            : gx < doc.size.width
              ? { x: gx, y: cy, side: "west", dist: dv }
              : { x: doc.size.width - 1, y: cy, side: "east", dist: dv };
      }
      out.rim = null;
      if (!onMap) {
        if (ty < 0 && tx >= 0 && tx < doc.size.width && ty > -1) out.rim = "north";
        else if (ty >= doc.size.length && tx >= 0 && tx < doc.size.width && ty < doc.size.length + 1) out.rim = "south";
        else if (tx < 0 && ty >= 0 && ty < doc.size.length && tx > -1) out.rim = "west";
        else if (tx >= doc.size.width && ty >= 0 && ty < doc.size.length && tx < doc.size.width + 1) out.rim = "east";
      }
      out.glyph = null;
      let best = Infinity;
      view.glyphs.forEach((g) => {
        const d = Math.hypot(w.x - g.cx, w.y - g.cy);
        if (d <= g.r + 3 && d < best) {
          best = d;
          out.glyph = g;
        }
      });
      return out;
    };

    // --- drawing -------------------------------------------------------------------------------

    function clear(n) {
      layer[n].replaceChildren();
    }

    function tileRect(parent, x, y, attrs) {
      return S("rect", Object.assign({ x: x * T, y: y * T, width: T, height: T }, attrs), parent);
    }

    function drawBase() {
      const doc = ed.doc;
      const holes = D.holeSet(doc);
      clear("base");
      clear("grid");
      let tiles = "";
      let grid = "";
      for (let y = 0; y < doc.size.length; y += 1) {
        for (let x = 0; x < doc.size.width; x += 1) {
          if (holes.has(x + "," + y)) continue;
          tiles += "M" + x * T + " " + y * T + "h" + T + "v" + T + "h" + -T + "z";
          grid += "M" + x * T + " " + y * T + "h" + T + "v" + T + "h" + -T + "z";
        }
      }
      S("path", { d: tiles, fill: "#fff" }, layer.base);
      S("path", { d: grid, fill: "none", stroke: "#cbd5e1", "stroke-width": 1, "vector-effect": "non-scaling-stroke" }, layer.grid);
    }

    function fillOf(doc, types) {
      const out = [];
      doc.elements.forEach((e) => {
        const t = types[e.type];
        if (t && t.placement === "fill" && e.tile[2] === ed.floor) out.push([e, t]);
      });
      return out;
    }

    function drawFills() {
      const doc = ed.doc;
      const types = D.typesOf(doc);
      clear("fills");
      if (doc.start && doc.start.z === ed.floor) {
        const t = { colour: "#0e7490" }; // the Line start mark (the Maze start is an element, drawn as a fill)
        tileRect(layer.fills, doc.start.x, doc.start.y, { fill: t.colour, opacity: 0.22, class: "med-start", "data-x": doc.start.x, "data-y": doc.start.y });
        S("text", { x: doc.start.x * T + 8, y: doc.start.y * T + 20, "font-size": 15, "font-weight": 800, fill: t.colour }, layer.fills, "S");
      }
      if (doc.league === "line") {
        // the evacuation zone, worked out from its walls and doors: a light tint, never a tile
        E.route.zoneTiles(doc).forEach((k) => {
          const [zx, zy, zz] = D.parseKey(k);
          if (zz === ed.floor) tileRect(layer.fills, zx, zy, { fill: "#dc2626", opacity: 0.08, class: "med-zone", "data-x": zx, "data-y": zy });
        });
      }
      fillOf(doc, types).forEach(([e, t]) => {
        const covers = D.effect(t, "no_entry");
        const g = S("g", { class: "med-fill", "data-id": e.id, "data-type": t.id, "data-x": e.tile[0], "data-y": e.tile[1] }, layer.fills);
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

    function drawDesigns() {
      const doc = ed.doc;
      clear("designs");
      if (doc.league !== "line") return;
      doc.tiles.forEach((t) => {
        if (t.z !== ed.floor) return;
        const d = doc.tile_set.designs[t.design];
        if (!d) return;
        const g = S("g", { class: "med-tile", "data-x": t.x, "data-y": t.y, transform: E.draw.placement(t.x * T, t.y * T, T, t.rotation, t.mirror) }, layer.designs);
        g.appendChild(E.draw.design(d));
        if (d.role !== "normal" && d.role) {
          S("rect", { x: 4, y: 4, width: 292, height: 292, fill: "none", stroke: d.role === "start" ? "#0e7490" : "#b91c1c", "stroke-width": 8, "stroke-dasharray": "24 14" }, g);
        }
      });
    }

    function drawOverlay() {
      const doc = ed.doc;
      clear("overlay");
      if (doc.league !== "maze" || !view.overlay) return;
      const a = ed.derived("maze", (d) => root.RCJMazeOverlay.analyse(d));
      if (!a.hasStart) return;
      const holes = D.holeSet(doc);
      for (let y = 0; y < doc.size.length; y += 1) {
        for (let x = 0; x < doc.size.width; x += 1) {
          if (holes.has(x + "," + y)) continue;
          const k = D.key(x, y, ed.floor);
          if (a.black.has(k)) continue;
          if (!a.reachable.has(k)) {
            const g = S("g", { class: "med-unreachable", "data-x": x, "data-y": y }, layer.overlay);
            tileRect(g, x, y, { fill: "rgba(220,38,38,.10)", stroke: "#dc2626", "stroke-dasharray": "6 5", "stroke-width": 2 });
            S("path", { d: "M" + x * T + " " + y * T + "l" + T + " " + T + "M" + (x + 1) * T + " " + y * T + "l" + -T + " " + T, stroke: "#dc2626", "stroke-width": 1.5, opacity: 0.6 }, g);
          } else if (!a.linear.has(k)) {
            const g = S("g", { class: "med-floating", "data-x": x, "data-y": y }, layer.overlay);
            tileRect(g, x, y, { fill: "url(#med-hatch)" });
            S("text", { x: x * T + 4, y: y * T + 12, "font-size": 10, "font-weight": 700, fill: "#334155" }, g, "floating");
          }
        }
      }
      root.RCJMazeOverlay.floatingWalls(a, doc).forEach((w) => {
        if (w.z !== ed.floor) return;
        const [x1, y1, x2, y2] = wallEnds(w);
        S("line", { x1, y1, x2, y2, class: "med-floating-wall", stroke: "#f97316", "stroke-width": 3, "stroke-dasharray": "7 5" }, layer.overlay);
      });
      if (ed.why && ed.why.walls) {
        ed.why.walls.forEach((w) => {
          if (w.z !== ed.floor) return;
          const [x1, y1, x2, y2] = wallEnds(w);
          S("line", { x1, y1, x2, y2, class: "med-why-wall", stroke: "#ea580c", "stroke-width": WALL + 8, opacity: 0.55, "stroke-linecap": "round" }, layer.overlay);
        });
      }
    }

    function wallEnds(w) {
      return w.side === "north" ? [w.x * T, w.y * T, (w.x + 1) * T, w.y * T] : [w.x * T, w.y * T, w.x * T, (w.y + 1) * T];
    }

    function drawWalls() {
      const doc = ed.doc;
      const maze = doc.league === "maze";
      const holes = D.holeSet(doc);
      clear("walls");
      // The border: every tile edge that has no tile beside it.
      let border = "";
      for (let y = 0; y < doc.size.length; y += 1) {
        for (let x = 0; x < doc.size.width; x += 1) {
          if (holes.has(x + "," + y)) continue;
          D.SIDES.forEach((side) => {
            if (!D.isBorder(doc, x, y, ed.floor, side)) return;
            const [ex, ey] = { north: [x, y], south: [x, y + 1], west: [x, y], east: [x + 1, y] }[side];
            border += side === "north" || side === "south" ? "M" + ex * T + " " + ey * T + "h" + T : "M" + ex * T + " " + ey * T + "v" + T;
          });
        }
      }
      S("path", { d: border, class: "med-border", fill: "none", stroke: maze ? "#0f172a" : "#94a3b8", "stroke-width": maze ? WALL : 3, "stroke-linecap": "square" }, layer.walls);
      doc.walls.forEach((w) => {
        if (w.z !== ed.floor) return;
        const [x1, y1, x2, y2] = wallEnds(w);
        S("line", { x1, y1, x2, y2, class: "med-wall", "data-x": w.x, "data-y": w.y, "data-side": w.side, stroke: "#0f172a", "stroke-width": WALL, "stroke-linecap": "square" }, layer.walls);
      });
    }

    // Where the glyph of each element sits on its tile, and how large it is.
    function layout() {
      const doc = ed.doc;
      const types = D.typesOf(doc);
      const crowd = new Map();
      const out = [];
      doc.elements.forEach((e) => {
        if (e.tile[2] !== ed.floor) return;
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

    function drawElements() {
      const doc = ed.doc;
      clear("elements");
      view.glyphs = layout();
      view.glyphs.forEach((g) => {
        const e = g.element;
        const node = S("g", { class: "med-el", "data-id": e.id, "data-type": e.type, "data-x": e.tile[0], "data-y": e.tile[1], transform: "translate(" + g.cx + " " + g.cy + ")" }, layer.elements);
        node.style.pointerEvents = "none";
        const state = stateOf(g.type, e);
        node.appendChild(E.draw.glyph(g.type, e, g.r, state));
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
      view.partners = [];
      D.partners(doc).forEach((p) => {
        if (p.tile[2] !== ed.floor) return;
        const cx = p.tile[0] * T + 50;
        const cy = p.tile[1] * T + 50;
        view.partners.push({ id: p.source.id, cx, cy, r: 18, from: p.back });
        const g = S("g", { class: "med-partner", "data-source": p.source.id, transform: "translate(" + cx + " " + cy + ")" }, layer.elements);
        S("circle", { r: 18, fill: "#fff", stroke: "#7c3aed", "stroke-width": 2, "stroke-dasharray": "4 4", opacity: 0.85 }, g);
        S("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": 13, "font-weight": 700, fill: "#7c3aed" }, g, "↕ " + (p.back + 1));
        g.style.pointerEvents = "none";
      });
    }

    // The state a glyph shows: a cognitive target's is worked out from its rings, never read.
    function stateOf(type, e) {
      const rf = E.draw.ringsField(type);
      if (rf) return root.RCJRings.state(e.attrs[rf.key], rf.rings);
      return e.attrs.state;
    }

    function drawBadges() {
      clear("badges");
      if (ed.doc.league !== "line") return;
      const r = ed.derived("route", (d) => E.route.route(d));
      const per = new Map();
      r.passages.forEach((p) => {
        if (p.tile[2] !== ed.floor) return;
        const k = p.tile.join(",");
        (per.get(k) || per.set(k, []).get(k)).push(p);
      });
      per.forEach((list, k) => {
        const [x, y] = k.split(",").map(Number);
        list.forEach((p, i) => {
          const g = S("g", { class: "med-badge", "data-n": p.n + 1, transform: "translate(" + (x * T + 14 + i * 22) + " " + (y * T + 86) + ")" }, layer.badges);
          S("circle", { r: 10, fill: p.checkpoint ? "#15803d" : "#0f172a" }, g);
          S("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": 10, "font-weight": 700, fill: "#fff" }, g, String(p.n + 1));
        });
      });
      ed.derived("mismatches", (d) => E.route.mismatches(d)).forEach((m) => {
        if (m.tile[2] !== ed.floor) return;
        const [x, y] = m.tile;
        const [ex, ey] = m.side === "east" ? [x + 1, y] : [x, y + 1];
        const [fx, fy] = m.side === "east" ? [ex, ey + 1] : [ex + 1, ey];
        S("line", { x1: ex * T, y1: ey * T, x2: fx * T, y2: fy * T, class: "med-mismatch", stroke: "#dc2626", "stroke-width": 7, "stroke-linecap": "round", opacity: 0.85 }, layer.badges);
      });
    }

    function drawMarks() {
      clear("marks");
      view.glyphs.forEach((g) => {
        if (!ed.marks.elements.has(g.id)) return;
        const m = S("g", { class: "med-bad", "data-id": g.id, transform: "translate(" + g.cx + " " + g.cy + ")" }, layer.marks);
        S("circle", { r: g.r + 6, fill: "rgba(220,38,38,.12)", stroke: "#dc2626", "stroke-width": 2.5, "stroke-dasharray": "5 3" }, m);
        S("circle", { cx: g.r + 4, cy: -g.r - 4, r: 8, fill: "#dc2626" }, m);
        S("text", { x: g.r + 4, y: -g.r - 3, "text-anchor": "middle", "dominant-baseline": "central", "font-size": 11, "font-weight": 800, fill: "#fff" }, m, "!");
      });
      const mark = (set, cls, colour) => set.forEach((k) => {
        const [x, y, z] = k.split(",").map(Number);
        if (z !== ed.floor) return;
        tileRect(layer.marks, x, y, { class: cls, "data-x": x, "data-y": y, fill: "none", stroke: colour, "stroke-width": 4, "stroke-dasharray": "10 6", rx: 4 });
      });
      mark(ed.marks.tiles, "med-bad-tile", "#dc2626");
      mark(ed.highlight || new Set(), "med-highlight", "#f26223");
    }

    // --- the interaction layer: cheap, redrawn on every hover ---------------------------------

    function rimBand(side) {
      const w = ed.doc.size.width * T;
      const l = ed.doc.size.length * T;
      return { north: [0, -T, w, T], south: [0, l, w, T], west: [-T, 0, T, l], east: [w, 0, T, l] }[side];
    }

    view.drawInteraction = () => {
      const doc = ed.doc;
      clear("interaction");
      const L = layer.interaction;
      L.style.pointerEvents = "none";
      if (ed.tool === "shape") {
        D.SIDES.forEach((side) => {
          const [x, y, w, h] = rimBand(side);
          const on = view.hover && view.hover.kind === "rim" && view.hover.side === side;
          S("rect", { x, y, width: w, height: h, class: "med-rim", fill: on ? "rgba(242,98,35,.2)" : "rgba(148,163,184,.08)", stroke: "#94a3b8", "stroke-dasharray": "8 6", "stroke-width": 1.5 }, L);
          S("text", { x: x + w / 2, y: y + h / 2, "text-anchor": "middle", "dominant-baseline": "central", "font-size": 34, fill: "#64748b" }, L, "+");
        });
      }
      const sel = ed.selection;
      if (sel && sel.kind === "tile" && sel.tile[2] === ed.floor) {
        tileRect(L, sel.tile[0], sel.tile[1], { class: "med-selected-tile", fill: "rgba(242,98,35,.10)", stroke: "#f26223", "stroke-width": 4 });
      }
      if (sel && sel.kind === "region" && sel.z === ed.floor) {
        const x0 = Math.min(sel.x0, sel.x1);
        const y0 = Math.min(sel.y0, sel.y1);
        S("rect", {
          x: x0 * T, y: y0 * T, width: (Math.abs(sel.x1 - sel.x0) + 1) * T, height: (Math.abs(sel.y1 - sel.y0) + 1) * T,
          class: "med-region", fill: "rgba(242,98,35,.08)", stroke: "#f26223", "stroke-width": 3, "stroke-dasharray": "10 6",
        }, L);
      }
      if (sel && sel.kind === "element") {
        const g = view.glyphs.find((q) => q.id === sel.id);
        if (g) {
          S("circle", { cx: g.cx, cy: g.cy, r: g.r + 5, class: "med-selected-el", fill: "none", stroke: "#f26223", "stroke-width": 3 }, L);
          const k = D.whereKey(g.type);
          if (k) {
            const centre = [g.element.tile[0] * T + 50, g.element.tile[1] * T + 50];
            const spots = (k === "wall" ? D.SIDES : D.CORNERS).map((where) => ({ where, angle: DIAL_ANGLE[where] }));
            const dial = E.draw.dial(k === "wall" ? 40 : 46, spots, g.element[k]);
            dial.setAttribute("transform", "translate(" + centre[0] + " " + centre[1] + ")");
            dial.style.pointerEvents = "none";
            L.appendChild(dial);
          }
        }
      }
      if (view.ghost) view.ghost(L, S);
      const h = view.hover;
      if (h) {
        const stroke = { stroke: "#f26223", "stroke-width": 3, fill: "rgba(242,98,35,.10)", class: "med-hover" };
        if (h.kind === "tile") tileRect(L, h.tile[0], h.tile[1], stroke);
        else if (h.kind === "edge") {
          const e = D.canonicalEdge(h.x, h.y, 0, h.side);
          const [a, b, c, d] = wallEnds({ x: e[0], y: e[1], side: e[3] });
          S("line", { x1: a, y1: b, x2: c, y2: d, class: "med-hover", stroke: "#f26223", "stroke-width": WALL + 4, opacity: 0.55, "stroke-linecap": "round" }, L);
        } else if (h.kind === "element") {
          const g = view.glyphs.find((q) => q.id === h.id);
          if (g) S("circle", { cx: g.cx, cy: g.cy, r: g.r + 4, class: "med-hover", fill: "rgba(242,98,35,.14)", stroke: "#f26223", "stroke-width": 3 }, L);
        } else if (h.kind === "corner") {
          const [cx, cy] = CORNER_AT[h.corner];
          S("circle", { cx: h.tile[0] * T + cx, cy: h.tile[1] * T + cy, r: 14, class: "med-hover", fill: "rgba(242,98,35,.14)", stroke: "#f26223", "stroke-width": 3 }, L);
        } else if (h.kind === "wallspot") {
          const [cx, cy] = WALL_AT[h.side];
          S("circle", { cx: h.tile[0] * T + cx, cy: h.tile[1] * T + cy, r: 17, class: "med-hover", fill: "rgba(242,98,35,.14)", stroke: "#f26223", "stroke-width": 3 }, L);
        } else if (h.kind === "rect") {
          S("rect", { x: h.x0 * T, y: h.y0 * T, width: (h.x1 - h.x0 + 1) * T, height: (h.y1 - h.y0 + 1) * T, class: "med-hover", fill: "rgba(242,98,35,.06)", stroke: "#f26223", "stroke-width": 3, "stroke-dasharray": "8 5" }, L);
        } else if (h.kind === "rim") {
          const [x, y, w, hh] = rimBand(h.side);
          S("rect", { x, y, width: w, height: hh, class: "med-hover", fill: "none", stroke: "#f26223", "stroke-width": 4 }, L);
        } else if (h.kind === "line") {
          S("line", { x1: h.x1 * T, y1: h.y1 * T, x2: h.x2 * T, y2: h.y2 * T, class: "med-hover", stroke: "#f26223", "stroke-width": WALL + 4, opacity: 0.45, "stroke-linecap": "round" }, L);
        }
      }
      if (view.cursor && view.cursor[2] === ed.floor && document.activeElement === svg) {
        tileRect(L, view.cursor[0], view.cursor[1], { class: "med-cursor", fill: "none", stroke: "#0f172a", "stroke-width": 3, "stroke-dasharray": "6 4" });
      }
    };

    view.setHover = (h) => {
      view.hover = h;
      view.drawInteraction();
    };

    view.render = () => {
      queued = false;
      drawBase();
      drawFills();
      drawDesigns();
      drawOverlay();
      drawWalls();
      drawElements();
      drawBadges();
      drawMarks();
      view.drawInteraction();
    };

    view.schedule = () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(view.render);
    };

    ["change", "live", "floor", "marks", "select", "tool"].forEach((n) => ed.on(n, view.schedule));
    svg.addEventListener("focus", view.drawInteraction);
    svg.addEventListener("blur", view.drawInteraction);

    // --- zoom buttons, wheel and pinch ---------------------------------------------------------

    const bar = document.createElement("div");
    bar.className = "med-zoom";
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", gettext("Zoom"));
    [
      ["in", "+", gettext("Zoom in"), () => view.zoomBy(1.25)],
      ["out", "−", gettext("Zoom out"), () => view.zoomBy(0.8)],
      ["fit", pgettext("zoom button", "Fit"), gettext("Fit the map to the window"), () => view.fit()],
    ].forEach(([zoom, text, label, fn]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn btn-sm";
      b.textContent = text;
      b.title = label;
      b.setAttribute("aria-label", label);
      b.dataset.zoom = zoom;
      b.addEventListener("click", fn);
      bar.appendChild(b);
    });
    host.appendChild(bar);

    svg.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const r = svg.getBoundingClientRect();
      const k = Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0015));
      view.zoomBy(k, ev.clientX - r.left, ev.clientY - r.top);
    }, { passive: false });

    // Two fingers: pinch to zoom, drag to pan. A touch that turns out to be the first of two cancels the
    // tool's gesture (`view.pinching` tells the tools to leave the pointer alone).
    const touches = new Map();
    let pinch = null;
    const reach = () => {
      const [a, b] = Array.from(touches.values());
      return { d: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    };
    svg.addEventListener("pointerdown", (ev) => {
      if (ev.pointerType !== "touch") return;
      touches.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      if (touches.size === 2) {
        view.pinching = true;
        ed.cancel();
        pinch = reach();
      }
    }, true);
    svg.addEventListener("pointermove", (ev) => {
      if (!touches.has(ev.pointerId)) return;
      touches.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      if (touches.size !== 2 || !pinch) return;
      const now = reach();
      const r = svg.getBoundingClientRect();
      view.panBy(now.x - pinch.x, now.y - pinch.y);
      view.zoomBy(now.d / pinch.d, now.x - r.left, now.y - r.top);
      pinch = now;
      ev.stopImmediatePropagation();
    }, true);
    const lift = (ev) => {
      touches.delete(ev.pointerId);
      if (touches.size < 2) pinch = null;
      if (!touches.size) view.pinching = false;
    };
    svg.addEventListener("pointerup", lift, true);
    svg.addEventListener("pointercancel", lift, true);

    window.addEventListener("resize", () => view.fit());
    view.render();
    requestAnimationFrame(() => view.fit());
    return view;
  }

  E.view = { mount, T, DIAL_ANGLE, WALL_AT, CORNER_AT };
})(this);
