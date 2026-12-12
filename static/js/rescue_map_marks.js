/*
 * How a placed element looks in the Maze builders: a letter for a letter victim, a face for a
 * state, the five rings of a cognitive target, a short code for anything else; a type the rules do
 * not know is a "?". Shared by the grid and the inspector. Everything is read from the element's
 * type and its attributes: a type with a rings attribute is drawn as rings, a type whose `state`
 * choice is harmed / stable / unharmed as a face, a type with a `glyph` as that letter.
 *
 * Browser: window.RCJMapMarks.
 */
(function (root) {
  "use strict";

  const SVG = "http://www.w3.org/2000/svg";
  // The words the rules use for a victim's state, and the face each is drawn with.
  const FACES = { harmed: "sad", stable: "neutral", unharmed: "happy" };
  const MOUTHS = { sad: "M5 12 Q8 8.5 11 12", neutral: "M5 11 H11", happy: "M5 10 Q8 13.5 11 10" };

  function svg(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach((k) => node.setAttribute(k, attrs[k]));
    return node;
  }

  // A face for a state word (harmed, stable, unharmed), or null for any other word.
  function face(state) {
    const kind = FACES[state];
    if (!kind) return null;
    const node = svg("svg", { viewBox: "0 0 16 16", class: "maze-face", "aria-hidden": "true", focusable: "false" });
    node.appendChild(svg("circle", { cx: 8, cy: 8, r: 7, fill: "#fde68a", stroke: "#78350f", "stroke-width": 1 }));
    node.appendChild(svg("circle", { cx: 5.6, cy: 6.2, r: 1, fill: "#78350f" }));
    node.appendChild(svg("circle", { cx: 10.4, cy: 6.2, r: 1, fill: "#78350f" }));
    node.appendChild(svg("path", { d: MOUTHS[kind], fill: "none", stroke: "#78350f", "stroke-width": 1.2, "stroke-linecap": "round" }));
    return node;
  }

  function attribute(type, kind) {
    return ((type && type.attributes) || []).find((a) => a.kind === kind) || null;
  }

  function stateWord(type, element) {
    const attr = ((type && type.attributes) || []).find((a) => a.kind === "choice" && a.key === "state");
    const value = attr && (element.attrs || {})[attr.key];
    return typeof value === "string" ? value : "";
  }

  // The word that says what a placement is, for labels: "Smiley victim (harmed)".
  function describe(type, element, Rings) {
    if (!type) return element.type + " (not linked)";
    const rings = attribute(type, "rings");
    let detail = "";
    if (rings && Array.isArray((element.attrs || {})[rings.key])) detail = Rings.state(element.attrs[rings.key], rings.rings) || "";
    else detail = stateWord(type, element);
    return type.name + (element.attrs && element.attrs.name ? " “" + element.attrs.name + "”" : "") + (detail ? " (" + detail + ")" : "");
  }

  /*
   * The node of one placement. `type` is its element type (undefined: not linked). An element on an
   * edge gets the class `side-<edge>`; `data-element` carries its id.
   */
  function node(type, element, Rings) {
    const span = document.createElement("span");
    span.className = "maze-mark";
    span.dataset.element = element.id;
    if (element.edge) span.classList.add("side-" + element.edge);
    if (!type) {
      span.classList.add("is-unknown");
      span.textContent = "?";
      span.title = element.type + ": not linked to the rules";
      return span;
    }
    span.dataset.type = type.id;
    span.style.setProperty("--swatch", type.colour || "#64748b");
    const rings = attribute(type, "rings");
    const state = stateWord(type, element);
    if (rings && Array.isArray((element.attrs || {})[rings.key])) {
      span.classList.add("is-rings");
      span.style.backgroundImage = Rings.background(element.attrs[rings.key]);
    } else if (state && face(state)) {
      span.classList.add("is-face");
      span.appendChild(face(state));
    } else {
      span.classList.add(element.edge ? "is-letter" : "is-badge");
      span.textContent = type.glyph || type.symbol || type.id;
    }
    span.title = describe(type, element, Rings);
    return span;
  }

  root.RCJMapMarks = { FACES, face, describe, node, attribute, stateWord };
})(this);
