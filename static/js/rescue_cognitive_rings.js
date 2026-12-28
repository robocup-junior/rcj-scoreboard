/*
 * Cognitive targets in the map builders: five concentric rings, each one colour, and the victim
 * state their sum gives. Three parts: the rule (`state`, `total`, the twin of rescue/maps/rings.py,
 * tested on rescue/tests/fixtures/rings.json), the generator (`pattern`: a pattern for a wanted state,
 * drawn uniformly among all that give it) and the rings control of the inspector (`mount`).
 *
 * The printed colours and the ring geometry (ring 1 in the centre, each ring one fifth wider) and the
 * idea of a generator come from the Rescue CMS (https://github.com/robocup-junior/rcj-rescue-cms,
 * public/javascripts/cognitive_target.js and the Maze map editor), under its MIT licence:
 *
 *   The MIT License (MIT)
 *
 *   Copyright (c) 2016 Fredrik Lofgren
 *
 *   Permission is hereby granted, free of charge, to any person obtaining a copy of this software
 *   and associated documentation files (the "Software"), to deal in the Software without
 *   restriction, including without limitation the rights to use, copy, modify, merge, publish,
 *   distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
 *   Software is furnished to do so, subject to the following conditions:
 *
 *   The above copyright notice and this permission notice shall be included in all copies or
 *   substantial portions of the Software.
 *
 *   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
 *   BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
 *   NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
 *   DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 *   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
 *
 * Changed from the CMS: the generator is a pure function that picks uniformly among the patterns
 * of the wanted state (the CMS draws random patterns until one fits); the control is written for
 * this site's design.
 * Browser: window.RCJRings. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.RCJRings = factory();
})(this, function () {
  "use strict";

  // The printed colours (CMS cognitive_target.js) and their names.
  const PRINT = { K: "#000000", R: "#ee0000", Y: "#ffff00", G: "#00b050", B: "#00b0f0" };
  const NAMES = { K: gettext("Black"), R: gettext("Red"), Y: gettext("Yellow"), G: gettext("Green"), B: gettext("Blue") };
  const DEFAULT_COUNT = 5;

  function count(rule) {
    return Number(rule.count || DEFAULT_COUNT);
  }

  // The sum of the ring values, or null when `rings` is not a full pattern of the rule's colours.
  function total(rings, rule) {
    if (!Array.isArray(rings) || rings.length !== count(rule)) return null;
    let sum = 0;
    for (const ring of rings) {
      if (typeof ring !== "string" || !Object.prototype.hasOwnProperty.call(rule.colours, ring)) return null;
      sum += rule.colours[ring];
    }
    return sum;
  }

  // The state a pattern gives: the state whose sum it makes, else the rule's `other`; null for no full pattern.
  function state(rings, rule) {
    const sum = total(rings, rule);
    if (sum === null) return null;
    const found = Object.keys(rule.states).find((s) => rule.states[s] === sum);
    return found !== undefined ? found : rule.other || "";
  }

  // Every state a pattern can give: the rule's states, then `other`.
  function stateNames(rule) {
    return Object.keys(rule.states).concat(rule.other ? [rule.other] : []);
  }

  // All rings the colour worth nothing.
  function blank(rule) {
    const zero = Object.keys(rule.colours).find((c) => rule.colours[c] === 0) || Object.keys(rule.colours)[0];
    return new Array(count(rule)).fill(zero);
  }

  const cache = new Map();

  function patternsOf(rule) {
    const id = JSON.stringify([rule.colours, rule.states, rule.other, count(rule)]);
    if (!cache.has(id)) {
      const by = {};
      const colours = Object.keys(rule.colours);
      const walk = (so_far) => {
        if (so_far.length === count(rule)) {
          const s = state(so_far, rule);
          (by[s] = by[s] || []).push(so_far.slice());
          return;
        }
        colours.forEach((c) => { so_far.push(c); walk(so_far); so_far.pop(); });
      };
      walk([]);
      cache.set(id, by);
    }
    return cache.get(id);
  }

  // A pattern of `wanted`, drawn uniformly among all that give it (`rng`: () => [0, 1)). `previous`:
  // a pattern to avoid, redrawn once when it comes up again. null when no pattern gives `wanted`.
  function pattern(wanted, rule, rng, previous) {
    const found = patternsOf(rule)[wanted];
    if (!found || !found.length) return null;
    const draw = () => found[Math.floor(rng() * found.length)].slice();
    let out = draw();
    if (previous && found.length > 1 && JSON.stringify(out) === JSON.stringify(previous)) out = draw();
    return out;
  }

  // The printed colour of a ring code.
  function colour(code) {
    return PRINT[code] || "#9ca3af";
  }

  // The CSS background of a round element showing the target (CMS `background`, ring 1 in the centre).
  function background(rings) {
    if (!Array.isArray(rings) || !rings.length) return "none";
    const n = rings.length;
    const stops = [];
    rings.forEach((code, i) => {
      const c = colour(code);
      stops.push(c + " " + (i ? "calc(" + (i * 100) / n + "% + 0.5px)" : "0"));
      stops.push(c + " " + (i < n - 1 ? "calc(" + ((i + 1) * 100) / n + "% - 0.5px)" : "calc(100% - 0.5px)"));
    });
    stops.push("transparent 100%");
    return "radial-gradient(circle closest-side, " + stops.join(", ") + ")";
  }

  function words(s) {
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
  }

  // --- the control -----------------------------------------------------------------------------

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /*
   * Draw the rings control into `host`: the rings as nested buttons (click a ring, then pick its
   * colour from the swatches below), the sum and the state they give, and the generator (a button per
   * state: it draws a random pattern of that state, and pressing it again draws another).
   * `options`: { rings (array), rule, disabled, rng, onChange(newRings), onDraw(state, newRings) }
   * (onDraw is called instead of onChange for a drawn pattern). Returns { update(rings) }.
   */
  function mount(host, options) {
    const rule = options.rule;
    const rng = options.rng || Math.random;
    const colours = Object.keys(rule.colours);
    let rings = options.rings.slice();
    let picked = null;
    host.replaceChildren();
    host.classList.add("rings-control");

    const target = el("div", { class: "rings-target", role: "group", "aria-label": gettext("Rings, from the centre outwards") });
    const buttons = [];
    for (let i = rings.length - 1; i >= 0; i -= 1) {
      const button = el("button", { type: "button", class: "rings-ring", "data-ring": String(i) });
      const size = ((i + 1) / rings.length) * 100;
      button.style.width = button.style.height = size + "%";
      if (options.disabled) button.disabled = true;
      button.addEventListener("click", () => { picked = picked === i ? null : i; paint(); });
      target.appendChild(button);
      buttons[i] = button;
    }
    const picker = el("div", { class: "rings-picker", role: "group", "aria-label": gettext("Colour of the chosen ring") });
    colours.forEach((code) => {
      const swatch = el("button", { type: "button", class: "rings-swatch", "data-colour": code, title: NAMES[code] + ", " + rule.colours[code] });
      swatch.style.background = colour(code);
      swatch.appendChild(el("span", { class: "visually-hidden" }, NAMES[code] + ", " + rule.colours[code]));
      if (options.disabled) swatch.disabled = true;
      swatch.addEventListener("click", () => {
        if (picked === null) return;
        change(rings.map((c, at) => (at === picked ? code : c)));
      });
      picker.appendChild(swatch);
    });
    const readout = el("p", { class: "rings-readout", role: "status" });
    const generator = el("div", { class: "rings-generator", role: "group", "aria-label": gettext("Draw a pattern") });
    generator.appendChild(el("span", { class: "rings-generator-label" }, gettext("Draw one that is")));
    stateNames(rule).forEach((s) => {
      const button = el("button", { type: "button", class: "btn btn-sm", "data-generate": s }, words(s));
      if (options.disabled) button.disabled = true;
      button.addEventListener("click", () => draw(s));
      generator.appendChild(button);
    });
    host.append(target, picker, readout, generator);

    function draw(wanted) {
      const next = pattern(wanted, rule, rng, rings);
      if (!next) return;
      rings = next;
      paint();
      if (options.onDraw) options.onDraw(wanted, next.slice());
      else if (options.onChange) options.onChange(next.slice());
    }

    function change(next) {
      rings = next;
      paint();
      if (options.onChange) options.onChange(next.slice());
    }

    function paint() {
      rings.forEach((code, i) => {
        buttons[i].style.background = colour(code);
        buttons[i].setAttribute("aria-pressed", String(picked === i));
        const ring = { ring: i + 1, colour: NAMES[code] || code, value: rule.colours[code] };
        const label = options.disabled
          ? interpolate(gettext("Ring %(ring)s: %(colour)s, %(value)s"), ring, true)
          : interpolate(gettext("Ring %(ring)s: %(colour)s, %(value)s. Click to choose its colour"), ring, true);
        buttons[i].setAttribute("aria-label", label);
        buttons[i].title = label;
      });
      picker.hidden = picked === null;
      picker.querySelectorAll("[data-colour]").forEach((b) => b.setAttribute("aria-pressed", String(picked !== null && rings[picked] === b.dataset.colour)));
      const sum = total(rings, rule);
      readout.replaceChildren();
      readout.append(
        interpolate(gettext("Sum %(sum)s:"), { sum: sum === null ? "?" : sum }, true) + " ",
        el("strong", { class: "rings-state", "data-state": state(rings, rule) || "" }, words(state(rings, rule)) || gettext("No pattern"))
      );
    }

    paint();
    return { update(next) { rings = next.slice(); paint(); } };
  }

  return { PRINT, NAMES, total, state, stateNames, blank, pattern, colour, background, words, mount };
});
