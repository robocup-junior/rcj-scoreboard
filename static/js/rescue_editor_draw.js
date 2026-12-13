/*
 * What the editor draws, as SVG nodes: a Line tile design from its shapes (or its picture), the glyph
 * of an element (an icon, a letter, a smiley's face, the rings of a cognitive target), and the dial.
 * Pure drawing: nothing here knows the document or the editor.
 *
 * Browser: window.RCJEditor.draw.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const NS = "http://www.w3.org/2000/svg";
  const TILE_MM = 300;
  const MARKER_MM = 25;

  function svg(name, attrs, parent, text) {
    const node = document.createElementNS(NS, name);
    Object.keys(attrs || {}).forEach((k) => node.setAttribute(k, attrs[k]));
    if (text !== undefined) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  }

  // The circle arc a -> b -> c: centre, radius, how it turns.
  function arcGeom(a, b, c) {
    const d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]));
    if (Math.abs(d) < 1e-9) return null;
    const sa = a[0] * a[0] + a[1] * a[1];
    const sb = b[0] * b[0] + b[1] * b[1];
    const sc = c[0] * c[0] + c[1] * c[1];
    const cx = (sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d;
    const cy = (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d;
    const clockwise = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) > 0;
    const start = Math.atan2(a[1] - cy, a[0] - cx);
    const turn = Math.atan2(c[1] - cy, c[0] - cx) - start;
    const tau = 2 * Math.PI;
    const mag = ((((clockwise ? turn : -turn) % tau) + tau) % tau);
    return { r: Math.hypot(a[0] - cx, a[1] - cy), clockwise, large: mag > Math.PI };
  }

  function shapeD(s) {
    const p = s.points;
    let d = "M" + p[0][0] + " " + p[0][1];
    if (s.kind === "arc") {
      const g = arcGeom(p[0], p[1], p[2]);
      if (g) return d + "A" + g.r + " " + g.r + " 0 " + (g.large ? 1 : 0) + " " + (g.clockwise ? 1 : 0) + " " + p[2][0] + " " + p[2][1];
    }
    d += p.slice(1).map((q) => "L" + q[0] + " " + q[1]).join("");
    return s.kind === "area" ? d + "Z" : d;
  }

  // A design in tile millimetres (300 x 300): its picture, or its shapes (areas first, so a line is
  // never hidden under a fill).
  function design(d, tileBase) {
    const g = svg("g", { class: "med-design", "data-design": d.name || "" });
    if (d.kind === "picture" || !(d.shapes || []).length) {
      if (d.image) svg("image", { href: tileBase + d.image, width: TILE_MM, height: TILE_MM, preserveAspectRatio: "none" }, g);
      return g;
    }
    svg("rect", { width: TILE_MM, height: TILE_MM, fill: "#fff" }, g);
    const shapes = d.shapes;
    shapes.filter((s) => s.kind === "area").concat(shapes.filter((s) => s.kind !== "area" && s.kind !== "marker")).forEach((s) => {
      if (s.kind === "area") {
        svg("path", { d: shapeD(s), fill: s.colour, stroke: s.width ? s.colour : "none", "stroke-width": s.width, "stroke-linejoin": "round" }, g);
      } else {
        svg("path", { d: shapeD(s), fill: "none", stroke: s.colour, "stroke-width": s.width, "stroke-linecap": "round", "stroke-linejoin": "round" }, g);
      }
    });
    shapes.filter((s) => s.kind === "marker").forEach((s) => {
      const m = svg("g", { transform: "translate(" + s.points[0][0] + " " + s.points[0][1] + ") rotate(" + s.angle + ")" }, g);
      svg("rect", { x: -MARKER_MM / 2, y: -MARKER_MM / 2, width: MARKER_MM, height: MARKER_MM, fill: s.colour }, m);
      svg("path", { d: "M-6 0H6M2 -4L6 0L2 4", fill: "none", stroke: "#fff", "stroke-width": 1.5 }, m);
    });
    return g;
  }

  // The transform that puts a design (tile millimetres) on a tile whose top left corner is (px, py) in a
  // tile of `size` units: mirrored left to right first, then turned clockwise.
  function placement(px, py, size, rotation, mirror) {
    const k = size / TILE_MM;
    let t = "translate(" + px + " " + py + ") scale(" + k + ")";
    if (rotation) t += " rotate(" + rotation + " 150 150)";
    if (mirror) t += " translate(300 0) scale(-1 1)";
    return t;
  }

  // --- element glyphs -------------------------------------------------------------------------

  const FACE = {
    harmed: { fill: "#fca5a5", mouth: "M-6 7Q0 0 6 7" },
    stable: { fill: "#fde68a", mouth: "M-6 5H6" },
    unharmed: { fill: "#bbf7d0", mouth: "M-6 3Q0 10 6 3" },
  };

  // A smiley's face (sad harmed, neutral stable, happy unharmed) of radius r around (0, 0).
  function face(state, r) {
    const f = FACE[state] || { fill: "#e5e7eb", mouth: "M-6 5H6" };
    const g = svg("g", { class: "med-face", "data-state": state || "" });
    const k = r / 14;
    const inner = svg("g", { transform: "scale(" + k + ")" }, g);
    svg("circle", { r: 14, fill: f.fill, stroke: "#1f2937", "stroke-width": 1.4 }, inner);
    svg("circle", { cx: -4.5, cy: -4, r: 1.7, fill: "#1f2937" }, inner);
    svg("circle", { cx: 4.5, cy: -4, r: 1.7, fill: "#1f2937" }, inner);
    svg("path", { d: f.mouth, fill: "none", stroke: "#1f2937", "stroke-width": 1.6, "stroke-linecap": "round" }, inner);
    return g;
  }

  // The rings of a cognitive target as concentric discs, ring 1 in the centre.
  function rings(pattern, r) {
    const g = svg("g", { class: "med-rings" });
    const n = pattern.length;
    for (let i = n - 1; i >= 0; i -= 1) {
      svg("circle", { r: (r * (i + 1)) / n, fill: root.RCJRings.colour(pattern[i]), stroke: "rgba(0,0,0,.4)", "stroke-width": 0.8 }, g);
    }
    return g;
  }

  function initials(name) {
    const words = String(name || "?").trim().split(/\s+/);
    return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
  }

  // The src of an svg or png icon for an <image>: an image never runs script or loads anything, so
  // whatever a file or a draft holds is drawn without being parsed here. null: nothing to draw.
  function iconSrc(ic, colour) {
    if (ic.kind === "png" && /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(ic.value)) return ic.value;
    if (ic.kind === "svg" && typeof ic.value === "string") {
      return "data:image/svg+xml;charset=utf-8," + encodeURIComponent(ic.value.replace(/currentColor/g, colour));
    }
    return null;
  }

  // The icon of a type as a node centred on (0, 0) in a box of 2 * r: its svg or png (as an image),
  // its text, or initials.
  function icon(type, r, colour) {
    const g = svg("g", { class: "med-icon" });
    const ic = type.icon;
    const src = ic && ic.kind !== "text" ? iconSrc(ic, colour) : null;
    if (src) {
      svg("image", { href: src, x: -r, y: -r, width: 2 * r, height: 2 * r, preserveAspectRatio: "xMidYMid meet" }, g);
    } else if (ic && ic.kind !== "text") {
      svg("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": r * 1.15, "font-weight": 700, fill: colour }, g, initials(type.name));
    } else {
      svg("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": r * (ic ? 1.5 : 1.15), "font-weight": 700, fill: colour }, g, ic ? ic.value : initials(type.name));
    }
    return g;
  }

  function isSmiley(type) {
    return !!(type.link && type.link.values && type.link.values.type === "smiley") && !(type.icon && type.icon.kind === "text");
  }

  function ringsField(type) {
    return (type.fields || []).find((f) => f.kind === "rings") || null;
  }

  // The glyph of one placed element (or of a type, for the palette): a node around (0, 0) of radius r.
  function glyph(type, element, r, state) {
    const g = svg("g", { class: "med-glyph" });
    const rf = ringsField(type);
    if (rf && element && Array.isArray(element.attrs[rf.key])) {
      g.appendChild(rings(element.attrs[rf.key], r));
      return g;
    }
    if (rf) {
      g.appendChild(rings(root.RCJRings.blank(rf.rings), r));
      return g;
    }
    if (isSmiley(type)) {
      g.appendChild(face(state || (element && element.attrs.state), r));
      return g;
    }
    svg("circle", { r, fill: "#fff", stroke: type.colour, "stroke-width": 2.2 }, g);
    g.appendChild(icon(type, r * 0.62, type.colour));
    return g;
  }

  // The rotation dial of an element on a wall or corner: a ring with four notches; the notch it
  // points at is lit. `positions`: [{where, angle}] (angle in degrees, 0 = east, clockwise).
  function dial(r, positions, current) {
    const g = svg("g", { class: "med-dial" });
    svg("circle", { r, fill: "rgba(255,255,255,.9)", stroke: "#f26223", "stroke-width": 2, "stroke-dasharray": "5 4" }, g);
    positions.forEach((p) => {
      const rad = (p.angle * Math.PI) / 180;
      const on = p.where === current;
      svg("circle", {
        cx: Math.cos(rad) * r, cy: Math.sin(rad) * r, r: on ? 7 : 5, class: "med-dial-notch", "data-where": p.where,
        fill: on ? "#f26223" : "#fff", stroke: "#f26223", "stroke-width": 2,
      }, g);
    });
    return g;
  }

  E.draw = { svg, shapeD, design, placement, face, rings, icon, glyph, dial, isSmiley, ringsField, initials, TILE_MM };
})(this);
