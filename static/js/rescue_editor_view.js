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
  const P = E.picture;
  const { T, WALL, WALL_AT, CORNER_AT, wallEnds, tileRect } = P;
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

    // What the document says is drawn by rescue_editor_picture.js, as on the judge screen's map.
    function drawBase() {
      clear("base");
      clear("grid");
      P.base(layer.base, layer.grid, ed.doc);
    }

    function drawFills() {
      clear("fills");
      P.fills(layer.fills, ed.doc, ed.floor);
    }

    function drawDesigns() {
      clear("designs");
      P.designs(layer.designs, ed.doc, ed.floor);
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

    function drawWalls() {
      clear("walls");
      P.walls(layer.walls, ed.doc, ed.floor, true);
    }

    function drawElements() {
      clear("elements");
      view.glyphs = P.layout(ed.doc, ed.floor);
      view.partners = P.elements(layer.elements, ed.doc, ed.floor, view.glyphs);
    }

    function drawBadges() {
      clear("badges");
      if (ed.doc.league !== "line") return;
      P.badges(layer.badges, ed.derived("route", (d) => E.route.route(d)), ed.floor);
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
