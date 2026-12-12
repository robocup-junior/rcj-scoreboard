/**
 * The map builder's Elements mode for the Line and Maze editors (rescue_map_editor.js,
 * rescue_maze_map_editor.js): a palette of the element types the stage's rule set gives, placing and
 * removing by click or keyboard, the tile inspector, and the two cards (what the judge taps, the
 * checks) that the server works out for the map on screen.
 *
 * The editors keep the map; this module reaches it through `root.rcjMap` (definition, floor,
 * setFloor, edit, serialize) and the `map:render`, `map:tile` and `map:wall` events they raise. The
 * placing rules are rescue_map_placement.js. The palette is the JSON script `#map-element-types`
 * and knows nothing about a tournament, so a builder without one can use the same partial.
 */
(function () {
  "use strict";

  const P = window.RCJMapPlacement;

  function esc(text) {
    return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  function tileName(key) {
    const [x, y, z] = P.parseTile(key);
    return "(" + x + ", " + y + (z ? ", floor " + z : "") + ")";
  }

  function init(root) {
    const wrap = root.querySelector("[data-map-elements]");
    const host = root.rcjMap;
    if (!wrap || !host) return;
    const kind = host.kind;
    const types = JSON.parse(wrap.querySelector("#map-element-types").textContent || "[]");
    const typeById = Object.fromEntries(types.map((t) => [t.id, t]));
    const locked = wrap.hasAttribute("data-locked");
    const panel = wrap.querySelector("[data-elements-panel]");
    const paletteEl = wrap.querySelector("[data-elements-palette]");
    const edgeEl = wrap.querySelector("[data-elements-edge]");
    const inspectorEl = wrap.querySelector("[data-elements-inspector]");
    const statusEl = wrap.querySelector("[data-elements-status]");
    const summaryEl = wrap.querySelector("[data-elements-summary]");
    const cardsEl = wrap.querySelector("[data-elements-cards]");
    const gridEl = root.querySelector("[data-map-grid], [data-maze-grid]");
    const token = root.querySelector("[name=csrfmiddlewaretoken]");

    let mode = "geometry";
    let armed = null;
    let edge = "top";
    let inspected = null;
    let focusKey = null;
    let restoreFocus = false;
    let sentBody = null;
    let timer = null;
    let sequence = 0;

    function say(message, bad) {
      statusEl.textContent = message || "";
      statusEl.classList.toggle("is-danger", !!bad);
    }

    function definition() {
      return host.definition();
    }

    // ---- mode -------------------------------------------------------------------------------

    function setMode(next) {
      mode = next;
      wrap.querySelectorAll("[data-map-mode]").forEach((btn) => {
        const on = btn.dataset.mapMode === next;
        btn.setAttribute("aria-pressed", String(on));
        btn.classList.toggle("btn-primary", on);
      });
      panel.hidden = next !== "elements";
      root.dataset.mapMode = next;
      gridEl.classList.toggle("is-placing", next === "elements");
      decorate();
    }

    // ---- palette ----------------------------------------------------------------------------

    function renderPalette() {
      if (!paletteEl) return;
      const def = definition();
      paletteEl.innerHTML = "";
      types.forEach((t) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "map-element-chip";
        btn.style.setProperty("--swatch", t.colour);
        btn.dataset.type = t.id;
        btn.disabled = locked;
        btn.setAttribute("aria-pressed", String(!!armed && armed.id === t.id));
        btn.innerHTML = '<span class="sym">' + esc(t.symbol) + "</span> " + esc(t.name) + ' <span class="count">' + P.count(def, kind, t) + "</span>";
        btn.addEventListener("click", () => {
          armed = armed && armed.id === t.id ? null : t;
          say(armed ? armed.name + " is armed: click a tile." : "No element type is armed.");
          renderPalette();
          renderEdge();
        });
        paletteEl.appendChild(btn);
      });
    }

    function renderEdge() {
      if (!edgeEl) return;
      edgeEl.hidden = !types.some(P.onEdge);
      edgeEl.querySelectorAll("[data-edge]").forEach((btn) => {
        const on = btn.dataset.edge === edge;
        btn.setAttribute("aria-pressed", String(on));
        btn.classList.toggle("btn-primary", on);
      });
    }

    if (edgeEl) {
      edgeEl.addEventListener("click", (event) => {
        const btn = event.target.closest("[data-edge]");
        if (!btn) return;
        edge = btn.dataset.edge;
        renderEdge();
        if (inspected) renderInspector();
      });
    }

    // ---- placing ----------------------------------------------------------------------------

    // how: "toggle" (a click), "add" (the inspector) or "remove" (Shift+click, Delete, the inspector).
    function apply(type, key, edgeName, how) {
      if (locked) return;
      const def = definition();
      const withEdge = P.onEdge(type);
      const here = P.placements(def, kind, type).filter((p) => p.tile === key && (!withEdge || p.edge === edgeName));
      const removing = how === "remove" || (how === "toggle" && type.store.kind !== "count" && here.length > 0);
      try {
        host.edit(() => (removing ? P.remove : P.place)(def, kind, type, key, edgeName));
      } catch (error) {
        if (!(error instanceof P.PlacementError)) throw error;
        say(error.message, true);
        return;
      }
      say((removing ? "Removed " : "Placed ") + type.name + (withEdge ? " on the " + edgeName + " edge" : "") + " at tile " + tileName(key) + ".");
    }

    // The editor draws its grid again after a change; the tile in use keeps the focus.
    function applyKeepingFocus(type, key, edgeName, how) {
      restoreFocus = true;
      try {
        apply(type, key, edgeName, how);
      } finally {
        restoreFocus = false;
      }
    }

    function edgeFromPointer(event, cell) {
      if (!event || !event.detail || !cell) return null; // detail 0: Enter or Space on the focused tile
      const r = cell.getBoundingClientRect();
      const dx = (event.clientX - (r.left + r.width / 2)) / r.width;
      const dy = (event.clientY - (r.top + r.height / 2)) / r.height;
      if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? "right" : "left";
      return dy > 0 ? "bottom" : "top";
    }

    root.addEventListener("map:tile", (event) => {
      if (mode !== "elements") return;
      event.preventDefault();
      const { x, y, z, event: click, cell } = event.detail;
      const key = P.tileKey(x, y, z);
      focusKey = key;
      if (!armed) {
        select(key);
        say("Tile " + tileName(key) + " selected. Pick an element type to place.");
        return;
      }
      if (P.onEdge(armed)) {
        const picked = edgeFromPointer(click, cell);
        if (picked) edge = picked;
      }
      inspected = key;
      applyKeepingFocus(armed, key, edge, click && click.shiftKey ? "remove" : "toggle");
    });

    root.addEventListener("map:wall", (event) => {
      if (mode === "elements") event.preventDefault(); // walls are geometry
    });

    // ---- the grid: marks, names, roving focus, keys ----------------------------------------

    function tileButtons() {
      return gridEl.querySelectorAll("[data-x]");
    }

    function decorate() {
      const def = definition();
      const names = {};
      const marks = {};
      types.forEach((t) => {
        P.placements(def, kind, t).forEach((p) => {
          (names[p.tile] = names[p.tile] || []).push(t.name + (p.edge ? " (" + p.edge + ")" : "") + (p.n > 1 ? " \u00d7" + p.n : ""));
          if (t.store.kind === "element") (marks[p.tile] = marks[p.tile] || []).push({ symbol: t.symbol, colour: t.colour, name: t.name });
        });
      });
      (def.elements || []).forEach((e) => {
        if (typeById[e.type]) return;
        (names[e.tile] = names[e.tile] || []).push("unknown element " + e.type);
        (marks[e.tile] = marks[e.tile] || []).push({ symbol: "?", colour: "", name: e.type, unknown: true });
      });
      let reached = false;
      tileButtons().forEach((btn) => {
        const key = P.tileKey(+btn.dataset.x, +btn.dataset.y, +btn.dataset.z);
        btn.classList.toggle("is-inspected", key === inspected);
        btn.querySelectorAll(".map-el-marks").forEach((old) => old.remove());
        if (marks[key]) {
          const box = document.createElement("span");
          box.className = "map-el-marks";
          marks[key].forEach((m) => {
            const span = document.createElement("span");
            span.className = "map-el-mark" + (m.unknown ? " is-unknown" : "");
            span.style.setProperty("--swatch", m.colour || "var(--danger)");
            span.textContent = m.symbol;
            span.title = m.name;
            box.appendChild(span);
          });
          btn.appendChild(box);
        }
        if (mode === "elements") {
          btn.setAttribute("aria-label", "Tile " + tileName(key) + (names[key] ? ": " + names[key].join(", ") : ": nothing placed"));
          const home = key === focusKey || (!reached && focusKey === null);
          btn.tabIndex = home ? 0 : -1;
          reached = reached || home;
        } else {
          btn.removeAttribute("aria-label");
          btn.removeAttribute("tabindex");
        }
      });
      gridEl.querySelectorAll("button:not([data-x])").forEach((btn) => {
        if (mode === "elements") btn.tabIndex = -1;
        else btn.removeAttribute("tabindex");
      });
      if (mode === "elements" && !reached) {
        const first = tileButtons()[0];
        if (first) first.tabIndex = 0;
      }
    }

    gridEl.addEventListener("keydown", (event) => {
      if (mode !== "elements") return;
      const cell = event.target.closest("[data-x]");
      if (!cell) return;
      const step = kind === "maze" ? 2 : 1;
      const x = +cell.dataset.x;
      const y = +cell.dataset.y;
      const z = +cell.dataset.z;
      const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
      if (move) {
        const next = gridEl.querySelector('[data-x="' + (x + move[0]) + '"][data-y="' + (y + move[1]) + '"]');
        event.preventDefault();
        if (!next) return;
        focusKey = P.tileKey(+next.dataset.x, +next.dataset.y, z);
        tileButtons().forEach((btn) => { btn.tabIndex = btn === next ? 0 : -1; });
        next.focus();
        select(focusKey);
        say("Tile " + tileName(focusKey) + ".");
      } else if ((event.key === "Delete" || event.key === "Backspace") && armed) {
        event.preventDefault();
        focusKey = P.tileKey(x, y, z);
        inspected = focusKey;
        applyKeepingFocus(armed, focusKey, edge, "remove");
      }
    });

    root.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && mode === "elements" && armed) {
        armed = null;
        renderPalette();
        renderEdge();
        say("No element type is armed.");
      }
    });

    // ---- the inspector ----------------------------------------------------------------------

    function select(key) {
      inspected = key;
      renderInspector();
      tileButtons().forEach((btn) => {
        btn.classList.toggle("is-inspected", P.tileKey(+btn.dataset.x, +btn.dataset.y, +btn.dataset.z) === key);
      });
    }

    function renderInspector() {
      if (!inspectorEl) return;
      if (!inspected) {
        inspectorEl.innerHTML = '<p class="map-editor-hint mb-0">Click a tile to see what is placed on it and to add an element to it.</p>';
        return;
      }
      const def = definition();
      const rows = [];
      types.forEach((t) => {
        P.placements(def, kind, t).filter((p) => p.tile === inspected).forEach((p) => rows.push({ t, p }));
      });
      const list = rows.length
        ? "<ul class=\"map-elements-types\">" + rows.map(({ t, p }) =>
            '<li><span class="map-element-tag" style="--swatch: ' + esc(t.colour) + '"><span class="sym">' + esc(t.symbol) + "</span> " + esc(t.name) + "</span>" +
            (p.edge ? " " + esc(p.edge) + " edge" : "") + (p.n > 1 ? " \u00d7" + p.n : "") +
            ' <button type="button" class="btn btn-sm" data-remove-type="' + esc(t.id) + '"' + (p.edge ? ' data-remove-edge="' + p.edge + '"' : "") + (locked ? " disabled" : "") +
            ' aria-label="Remove ' + esc(t.name) + " from tile " + esc(tileName(inspected)) + '">Remove' + (p.n > 1 ? " one" : "") + "</button></li>").join("") + "</ul>"
        : '<p class="muted">Nothing is placed on this tile.</p>';
      const add = types.length
        ? '<div class="map-elements-add" role="group" aria-label="Add element"><span class="muted">Add element</span>' +
          types.map((t) =>
            '<button type="button" class="btn btn-sm" data-add-type="' + esc(t.id) + '"' + (locked ? " disabled" : "") + ">+ " + esc(t.name) +
            (P.onEdge(t) ? " (" + esc(edge) + ")" : "") + "</button>").join("") + "</div>"
        : "";
      inspectorEl.innerHTML = '<h4 class="map-elements-sub">Tile ' + esc(tileName(inspected)) + "</h4>" + list + add;
    }

    if (inspectorEl) {
      inspectorEl.addEventListener("click", (event) => {
        const remove = event.target.closest("[data-remove-type]");
        if (remove) {
          apply(typeById[remove.dataset.removeType], inspected, remove.dataset.removeEdge || null, "remove");
          return;
        }
        const add = event.target.closest("[data-add-type]");
        if (add) apply(typeById[add.dataset.addType], inspected, edge, "add");
      });
    }

    // ---- the cards --------------------------------------------------------------------------

    function showCards() {
      const inner = cardsEl.firstElementChild;
      if (inner && summaryEl) summaryEl.textContent = inner.dataset.cardsSummary || "";
    }

    async function fetchCards(body, mine) {
      const data = new FormData();
      data.append("csrfmiddlewaretoken", token ? token.value : "");
      data.append("action", "elements_preview");
      data.append("definition_json", body);
      try {
        const response = await fetch(wrap.closest("form").getAttribute("action") || window.location.href, { method: "POST", body: data });
        if (!response.ok) throw new Error(String(response.status));
        const html = await response.text();
        if (mine !== sequence) return; // a newer edit has its own answer coming
        cardsEl.innerHTML = html;
        showCards();
        decorateCards();
      } catch (error) {
        if (summaryEl) summaryEl.textContent = "The checks could not be updated.";
      }
    }

    // The cards are worked out by the server from the map on screen; the first answer came with the page.
    function refreshCards() {
      const body = JSON.stringify(host.serialize());
      if (body === sentBody) return;
      const first = sentBody === null;
      sentBody = body;
      if (first) return;
      sequence += 1;
      const mine = sequence;
      clearTimeout(timer);
      timer = setTimeout(() => fetchCards(body, mine), 250);
    }

    function decorateCards() {
      cardsEl.querySelectorAll("[data-select-tile]").forEach((btn) => {
        btn.classList.toggle("is-inspected-source", btn.dataset.selectTile === inspected);
      });
    }

    cardsEl.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-select-tile]");
      if (!btn) return;
      const key = btn.dataset.selectTile;
      const z = P.parseTile(key)[2];
      focusKey = key;
      inspected = key;
      if (z !== host.floor()) host.setFloor(z);
      select(key);
      const cell = gridEl.querySelector('[data-x="' + P.parseTile(key)[0] + '"][data-y="' + P.parseTile(key)[1] + '"]');
      if (cell) cell.focus();
    });

    // ---- keeping up with the editor ---------------------------------------------------------

    root.addEventListener("map:render", () => {
      renderPalette();
      renderEdge();
      if (inspected) renderInspector();
      decorate();
      if (restoreFocus && mode === "elements" && focusKey) {
        const [x, y] = P.parseTile(focusKey);
        const cell = gridEl.querySelector('[data-x="' + x + '"][data-y="' + y + '"]');
        if (cell) cell.focus();
      }
      refreshCards();
    });

    wrap.querySelectorAll("[data-map-mode]").forEach((btn) => btn.addEventListener("click", () => setMode(btn.dataset.mapMode)));
    renderPalette();
    renderEdge();
    renderInspector();
    showCards();
    refreshCards();
    decorate();
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-map-editor], [data-maze-editor]").forEach(init);
  });
})();
