/*
 * What the editor draws, as SVG nodes: a Line tile design from its shapes, the glyph
 * of an element (an icon, a letter, the rings of a cognitive target), and the dial.
 * Pure drawing: nothing here knows the document or the editor (the option of an
 * element comes from rescue_editor_doc.js).
 *
 * Browser: window.RCJEditor.draw.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const TILE_MM = 300;
  const MARKER_MM = 25;

  const svg = (...a) => root.rcj.svg(...a);
  const shapeD = (s) => root.RCJTileGeom.shapeD(s);

  // A design in tile millimetres (300 x 300): its shapes (areas first, so a line is never hidden
  // under a fill); a design with none is a blank tile.
  function design(d) {
    const g = svg("g", { class: "med-design", "data-design": d.name || "" });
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
      svg("text", { "text-anchor": "middle", "dominant-baseline": "central", "font-size": r * (!ic ? 1.15 : [...ic.value].length > 2 ? 1 : 1.5), "font-weight": 700, fill: colour }, g, ic ? ic.value : initials(type.name));
    }
    return g;
  }

  function ringsField(type) {
    return (type.fields || []).find((f) => f.kind === "rings") || null;
  }

  // The glyph of one placed element (or of a type, for the palette): a node around (0, 0) of radius
  // r. The picture is its option's (without an element: the first option's), else the type's. An
  // option's own picture that paints itself (a face, a file) is drawn whole, without the disc.
  function glyph(type, element, r) {
    const g = svg("g", { class: "med-glyph" });
    const option = E.doc.optionOf(type, element);
    const rf = ringsField(type);
    const ic = option && option.icon;
    if (rf && (ic ? ic.kind === "rings" : !option)) {
      const set = element && Array.isArray(element.attrs[rf.key]) ? element.attrs[rf.key] : E.doc.ringsOf(type, option) || root.RCJRings.blank(rf.rings);
      g.appendChild(rings(set, r));
      return g;
    }
    const src = ic && (ic.kind === "png" || (ic.kind === "svg" && !ic.value.includes("currentColor"))) ? iconSrc(ic, type.colour) : null;
    if (src) {
      svg("image", { href: src, x: -r, y: -r, width: 2 * r, height: 2 * r, preserveAspectRatio: "xMidYMid meet" }, g);
      return g;
    }
    svg("circle", { r, fill: "#fff", stroke: type.colour, "stroke-width": 2.2 }, g);
    g.appendChild(icon(ic && ic.kind !== "rings" ? { ...type, icon: ic } : type, r * 0.62, type.colour));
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

  E.draw = { svg, shapeD, design, placement, rings, icon, glyph, dial, ringsField, initials, TILE_MM };
})(this);
