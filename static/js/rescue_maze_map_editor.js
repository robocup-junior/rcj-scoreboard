/**
 * Rescue Maze map editor migrated from the CMS editor.
 *
 * Persisted definition shape mirrors the CMS MazeMap payload while staying
 * scoreboard-native: cell/wall grid in RescueMap.definition, metadata in
 * columns. Grid coordinates follow the CMS convention: a width x length
 * maze occupies a (2*width+1) x (2*length+1) coordinate space where
 * odd/odd positions are tiles, one-odd-one-even positions are walls, and
 * even/even positions are unused post corners.
 *
 * Linear / floating tiles and reachability come from rescue_maze_overlay.js
 * (the CMS algorithm, rescue_maze_linear.js); the server stores the same
 * answer as `isLinear` on save. Elements placed from the rule set's element
 * types are handled by rescue_map_elements.js, which talks to this editor
 * through `root.rcjMap` and the `map:render`, `map:tile` and `map:wall`
 * events.
 */
(function () {
  "use strict";

  // A victim marker on a tile edge is an element type of the stage's rule set (or the standard set):
  // the marker is the type's id, "None" no victim. The types come with the page (#map-element-types);
  // a marker the page does not know (a type the rules dropped) stays on the map as it is. A type with
  // a rings attribute is a ring target: its colours, values and states are that type's rule, read
  // from it, never named here. Deleted with this editor.
  const PALETTE = (() => {
    const el = document.getElementById("map-element-types");
    try { return JSON.parse((el && el.textContent) || "[]"); } catch (e) { return []; }
  })();
  const EDGE_TYPES = PALETTE.filter((t) => t.place === "edge");
  const VICTIM_TYPES = ["None"].concat(EDGE_TYPES.map((t) => t.id));
  const VICTIM_EDGES = ["top", "right", "bottom", "left"];
  const TILE_FLAGS = ["checkpoint", "black", "speedbump", "blue", "red", "ramp", "steps"];
  const RING_KEYS = ["ring1", "ring2", "ring3", "ring4", "ring5"];
  const RINGS = (() => {
    for (const t of EDGE_TYPES) {
      const attr = (t.attributes || []).find((a) => a.kind === "rings");
      if (attr) return attr.rings;
    }
    return null;
  })();
  const RING_COLORS = RINGS ? Object.keys(RINGS.colours) : [];
  const RING_COLOR_VALUES = RINGS ? RINGS.colours : {};
  const RING_STATUS_BY_TOTAL = {};
  if (RINGS) Object.keys(RINGS.states).forEach((state) => { RING_STATUS_BY_TOTAL[RINGS.states[state]] = state; });
  const RING_OTHER = RINGS ? RINGS.other : "other";
  const RING_STATUS_COLORS = { harmed: "#dc3545", stable: "#ffc107", unharmed: "#28a745" };

  function typeOf(id) {
    return EDGE_TYPES.find((t) => t.id === id);
  }

  function hasRings(id) {
    const t = typeOf(id);
    return !!(t && (t.attributes || []).some((a) => a.kind === "rings"));
  }

  function symbolOf(id) {
    const t = typeOf(id);
    return t ? t.symbol : id;
  }

  function statusColor(status) {
    return RING_STATUS_COLORS[status] || "#6c757d";
  }

  function key(x, y, z) {
    return x + "," + y + "," + z;
  }

  function parseKey(k) {
    return k.split(",").map((part) => parseInt(part, 10));
  }

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function intValue(input, fallback) {
    const value = parseInt(input && input.value, 10);
    return Number.isFinite(value) ? value : fallback;
  }

  function boolValue(input) {
    return !!(input && input.checked);
  }

  function emptyRings() {
    const zero = RING_COLORS.find((c) => RING_COLOR_VALUES[c] === 0) || RING_COLORS[0];
    return Object.fromEntries(RING_KEYS.map((k) => [k, zero]));
  }

  function ringTotal(rings) {
    return RING_KEYS.reduce((sum, k) => sum + (RING_COLOR_VALUES[rings[k]] || 0), 0);
  }

  function ringStatus(rings) {
    return RING_STATUS_BY_TOTAL[ringTotal(rings)] || RING_OTHER;
  }

  function normalizeRings(raw) {
    raw = raw && typeof raw === "object" ? raw : {};
    const rings = {};
    const zero = emptyRings();
    RING_KEYS.forEach((k) => { rings[k] = RING_COLORS.includes(raw[k]) ? raw[k] : zero[k]; });
    return rings;
  }

  function emptyTile() {
    return {
      checkpoint: false,
      black: false,
      speedbump: false,
      blue: false,
      red: false,
      ramp: false,
      steps: false,
      victims: { top: "None", right: "None", bottom: "None", left: "None" },
      cognitiveTargets: { top: null, right: null, bottom: null, left: null },
      changeFloorTo: null,
    };
  }

  function normalizeDefinition(data, form) {
    data = data && typeof data === "object" ? data : {};
    const width = Math.max(1, parseInt(data.width || intValue(form.querySelector("[data-map-width]"), 1), 10) || 1);
    const length = Math.max(1, parseInt(data.length || intValue(form.querySelector("[data-map-length]"), 1), 10) || 1);
    const height = Math.max(1, parseInt(data.height || intValue(form.querySelector("[data-map-height]"), 1), 10) || 1);
    const duration = Math.max(
      0,
      parseInt(data.duration || intValue(form.querySelector("[data-map-duration]"), 480), 10) || 480
    );
    const leagueType = data.leagueType === "entry" ? "entry" : "standard";
    const rawStart = data.startTile && typeof data.startTile === "object" ? data.startTile : {};
    let startTile = {
      x: parseInt(rawStart.x, 10) || 0,
      y: parseInt(rawStart.y, 10) || 0,
      z: parseInt(rawStart.z, 10) || 0,
    };
    const maxX = width * 2;
    const maxY = length * 2;
    const startValid =
      startTile.x % 2 === 1 && startTile.y % 2 === 1 &&
      startTile.x >= 0 && startTile.x <= maxX &&
      startTile.y >= 0 && startTile.y <= maxY &&
      startTile.z >= 0 && startTile.z < height;
    if (!startValid) startTile = { x: 0, y: 0, z: 0 };

    const cells = {};
    const rawCells = data.cells;
    const entries = [];
    if (rawCells && typeof rawCells === "object" && !Array.isArray(rawCells)) {
      Object.keys(rawCells).forEach((cellKey) => {
        const parts = cellKey.split(",").map((part) => parseInt(part, 10));
        if (parts.length === 3 && parts.every(Number.isFinite)) entries.push([parts, rawCells[cellKey]]);
      });
    } else if (Array.isArray(rawCells)) {
      rawCells.forEach((raw) => {
        if (!raw) return;
        const parts = [parseInt(raw.x, 10), parseInt(raw.y, 10), parseInt(raw.z || 0, 10)];
        if (parts.every(Number.isFinite)) entries.push([parts, raw]);
      });
    }
    entries.forEach(([[x, y, z], raw]) => {
      if (x < 0 || y < 0 || z < 0 || x > maxX || y > maxY || z >= height) return;
      const oddX = x % 2 === 1;
      const oddY = y % 2 === 1;
      if (!oddX && !oddY) return; // illegal post corner
      const cellKey = key(x, y, z);
      if (oddX && oddY) {
        const rawTile = raw.tile && typeof raw.tile === "object" ? raw.tile : raw;
        const rawVictims = rawTile.victims && typeof rawTile.victims === "object" ? rawTile.victims : {};
        const rawCognitive = rawTile.cognitiveTargets && typeof rawTile.cognitiveTargets === "object" ? rawTile.cognitiveTargets : {};
        let changeFloorTo = rawTile.changeFloorTo;
        changeFloorTo = changeFloorTo === null || changeFloorTo === undefined ? null : parseInt(changeFloorTo, 10);
        if (changeFloorTo !== null && (!Number.isFinite(changeFloorTo) || changeFloorTo < 0 || changeFloorTo >= height)) {
          changeFloorTo = null;
        }
        const victims = {};
        VICTIM_EDGES.forEach((edge) => {
          const value = rawVictims[edge];
          victims[edge] = typeof value === "string" && value ? value : "None";
        });
        const cognitiveTargets = {};
        VICTIM_EDGES.forEach((edge) => {
          if (!hasRings(victims[edge])) { cognitiveTargets[edge] = null; return; }
          const rawEdge = rawCognitive[edge] && typeof rawCognitive[edge] === "object" ? rawCognitive[edge] : {};
          cognitiveTargets[edge] = { rings: normalizeRings(rawEdge.rings) };
        });
        const tile = {
          checkpoint: !!rawTile.checkpoint,
          black: !!rawTile.black,
          speedbump: !!rawTile.speedbump,
          blue: !!rawTile.blue,
          red: !!rawTile.red,
          ramp: !!rawTile.ramp,
          steps: !!rawTile.steps,
          victims,
          cognitiveTargets,
          changeFloorTo,
        };
        if (leagueType === "entry") {
          tile.steps = false;
          tile.ramp = false;
          tile.blue = false;
          tile.victims = { top: "None", right: "None", bottom: "None", left: "None" };
          tile.cognitiveTargets = { top: null, right: null, bottom: null, left: null };
        }
        cells[cellKey] = { isTile: true, isWall: false, tile };
      } else if (raw.isWall) {
        cells[cellKey] = { isTile: false, isWall: true, halfWall: parseInt(raw.halfWall, 10) || 0 };
      }
    });

    return {
      name: data.name || form.querySelector("[name='name']").value || "",
      width,
      length,
      height,
      duration,
      finished: !!(data.finished || data.is_finished),
      leagueType,
      startTile,
      cells,
      elements: Array.isArray(data.elements) ? data.elements : [],
    };
  }

  function readInitialDefinition(root) {
    const script = root.querySelector("#maze-definition-data");
    if (!script) return {};
    try {
      return JSON.parse(script.textContent);
    } catch (err) {
      return {};
    }
  }

  function init(root) {
    const checking = root.hasAttribute("data-course-check");
    const form = checking ? root : root.querySelector("[data-maze-form]");
    const gridEl = root.querySelector("[data-maze-grid]");
    const floorEl = root.querySelector("[data-maze-floors]");
    const startStatusEl = root.querySelector("[data-maze-start-status]");
    const reachableStatusEl = root.querySelector("[data-maze-reachable-status]");
    const hiddenInput = root.querySelector("[data-map-definition-input]");
    const inputs = {
      name: form.querySelector("[name='name']"),
      width: form.querySelector("[data-map-width]"),
      length: form.querySelector("[data-map-length]"),
      height: form.querySelector("[data-map-height]"),
      duration: form.querySelector("[data-map-duration]"),
      finished: form.querySelector("[name='is_finished']"),
      leagueTypes: form.querySelectorAll("[data-map-league-type]"), // the radios of the League type pick list
    };

    let definition = normalizeDefinition(readInitialDefinition(root), form);
    let cells = definition.cells;
    let currentFloor = 0;
    const undoStack = [];
    const redoStack = [];

    function width() { return Math.max(1, intValue(inputs.width, definition.width || 1)); }
    function length() { return Math.max(1, intValue(inputs.length, definition.length || 1)); }
    function height() { return Math.max(1, intValue(inputs.height, definition.height || 1)); }
    function leagueType() { const picked = form.querySelector("[data-map-league-type]:checked"); return picked && picked.value === "entry" ? "entry" : "standard"; }

    function snapshot() {
      return JSON.stringify({ cells, startTile: definition.startTile, elements: definition.elements });
    }

    function saveHistory() {
      undoStack.push(snapshot());
      if (undoStack.length > 50) undoStack.shift();
      redoStack.length = 0;
      updateUndoRedoButtons();
    }

    function restoreSnapshot(snapshotText) {
      const data = JSON.parse(snapshotText);
      cells = data.cells || {};
      definition.cells = cells;
      definition.startTile = data.startTile || { x: 0, y: 0, z: 0 };
      definition.elements = data.elements || [];
      updateUndoRedoButtons();
      render();
    }

    // One undoable change made by `change()`; when it throws the map is put back and the error goes on.
    function edit(change) {
      const before = snapshot();
      try {
        change();
      } catch (error) {
        restoreSnapshot(before);
        throw error;
      }
      undoStack.push(before);
      if (undoStack.length > 50) undoStack.shift();
      redoStack.length = 0;
      updateUndoRedoButtons();
      render();
    }

    function updateUndoRedoButtons() {
      const undoBtn = root.querySelector("[data-maze-undo]");
      const redoBtn = root.querySelector("[data-maze-redo]");
      if (undoBtn) undoBtn.disabled = undoStack.length === 0;
      if (redoBtn) redoBtn.disabled = redoStack.length === 0;
    }

    function cellAt(x, y, z) {
      return cells[key(x, y, z)];
    }

    function isStartAt(x, y, z) {
      return definition.startTile.x === x && definition.startTile.y === y && definition.startTile.z === z;
    }

    function isStartSet() {
      return !(definition.startTile.x === 0 && definition.startTile.y === 0 && definition.startTile.z === 0);
    }

    function pruneOutOfBounds() {
      const maxX = width() * 2;
      const maxY = length() * 2;
      const maxZ = height();
      let changed = false;
      Object.keys(cells).forEach((cellKey) => {
        const [x, y, z] = parseKey(cellKey);
        if (x < 0 || y < 0 || z < 0 || x > maxX || y > maxY || z >= maxZ) {
          delete cells[cellKey];
          changed = true;
        }
      });
      if (!isStartSet()) return changed;
      const s = definition.startTile;
      if (s.x > maxX || s.y > maxY || s.z >= maxZ) {
        definition.startTile = { x: 0, y: 0, z: 0 };
        changed = true;
      }
      return changed;
    }

    function renderFloors() {
      if (!floorEl) return;
      floorEl.innerHTML = "";
      for (let z = height() - 1; z >= 0; z -= 1) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-sm" + (z === currentFloor ? " btn-primary" : "");
        btn.textContent = "F" + z;
        btn.addEventListener("click", () => { currentFloor = z; render(); });
        floorEl.appendChild(btn);
      }
    }

    function updateStatus(analysis) {
      if (startStatusEl) {
        if (isStartSet()) {
          startStatusEl.textContent = "";
          startStatusEl.classList.remove("is-danger");
        } else {
          startStatusEl.textContent = "No start position set. Click a tile and check \"Start\".";
          startStatusEl.classList.add("is-danger");
        }
      }
      if (reachableStatusEl) reachableStatusEl.textContent = analysis.hasStart ? window.RCJMazeOverlay.summary(analysis) : "";
    }

    function victimBadge(type, edge, tile) {
      const span = document.createElement("span");
      span.className = "maze-victim " + edge + " maze-victim-" + type.toLowerCase();
      if (hasRings(type)) {
        const rings = (tile.cognitiveTargets[edge] && tile.cognitiveTargets[edge].rings) || emptyRings();
        const status = ringStatus(rings);
        span.style.background = statusColor(status);
        span.textContent = "\u25CF";
        span.title = ((typeOf(type) || {}).name || type) + ": " + status;
      } else {
        span.textContent = symbolOf(type);
      }
      return span;
    }

    function renderTileCell(el, x, y, z, analysis) {
      const cell = cellAt(x, y, z);
      const tile = cell && cell.tile ? cell.tile : null;
      el.dataset.x = x;
      el.dataset.y = y;
      el.dataset.z = z;
      el.classList.toggle("is-black", !!(tile && tile.black));
      el.classList.toggle("is-blue", !!(tile && tile.blue));
      el.classList.toggle("is-red", !!(tile && tile.red));
      const tileKey = key(x, y, z);
      const lost = !!analysis && analysis.hasStart && !analysis.reachable.has(tileKey);
      const floating = !!analysis && analysis.hasStart && !lost && !analysis.linear.has(tileKey) && !(tile && tile.black);
      el.classList.toggle("is-unreachable", lost);
      el.classList.toggle("is-floating", floating);
      if (lost) el.setAttribute("aria-description", "Not reachable from the start");
      else if (floating) el.setAttribute("aria-description", "Floating tile");
      if (floating) {
        const label = document.createElement("span");
        label.className = "maze-floating-label";
        label.textContent = "Floating";
        el.appendChild(label);
      }
      if (isStartAt(x, y, z)) {
        const badge = document.createElement("span");
        badge.className = "maze-badge start";
        badge.textContent = "S";
        el.appendChild(badge);
      }
      if (tile && tile.checkpoint) {
        const badge = document.createElement("span");
        badge.className = "maze-badge checkpoint";
        badge.textContent = "CP";
        el.appendChild(badge);
      }
      if (tile && tile.speedbump) {
        const badge = document.createElement("span");
        badge.className = "maze-badge speedbump";
        badge.textContent = "SB";
        el.appendChild(badge);
      }
      if (tile && tile.ramp) {
        const badge = document.createElement("span");
        badge.className = "maze-badge ramp";
        badge.textContent = "R";
        el.appendChild(badge);
      }
      if (tile && tile.steps) {
        const badge = document.createElement("span");
        badge.className = "maze-badge steps";
        badge.textContent = "St";
        el.appendChild(badge);
      }
      if (tile && tile.changeFloorTo !== null && tile.changeFloorTo !== undefined && tile.changeFloorTo !== z) {
        const badge = document.createElement("span");
        badge.className = "maze-badge elevator";
        badge.textContent = "F" + tile.changeFloorTo;
        el.appendChild(badge);
      }
      if (tile) {
        VICTIM_EDGES.forEach((edge) => {
          const type = tile.victims[edge];
          if (type && type !== "None") el.appendChild(victimBadge(type, edge, tile));
        });
      }
    }

    function renderGrid() {
      const w = width();
      const l = length();
      const cols = w * 2 + 1;
      const rows = l * 2 + 1;
      gridEl.style.gridTemplateColumns = Array.from({ length: cols }, (_, i) => (i % 2 === 0 ? "14px" : "48px")).join(" ");
      gridEl.style.gridTemplateRows = Array.from({ length: rows }, (_, i) => (i % 2 === 0 ? "14px" : "48px")).join(" ");
      gridEl.innerHTML = "";
      const analysis = checking
        ? null
        : window.RCJMazeOverlay.analyse({ cells, startTile: definition.startTile, width: w, length: l, height: height() });
      for (let y = 0; y < rows; y += 1) {
        for (let x = 0; x < cols; x += 1) {
          const oddX = x % 2 === 1;
          const oddY = y % 2 === 1;
          const el = document.createElement("button");
          el.type = "button";
          if (!oddX && !oddY) {
            el.className = "maze-editor-post";
            el.disabled = true;
          } else if (oddX && oddY) {
            el.className = "maze-editor-tile";
            renderTileCell(el, x, y, currentFloor, analysis);
            if (checking) {
              el.dataset.checkTile = key((x - 1) / 2, (y - 1) / 2, currentFloor);
              const walls = [[0, -1, "top"], [1, 0, "right"], [0, 1, "bottom"], [-1, 0, "left"]]
                .filter(([dx, dy]) => cellAt(x + dx, y + dy, currentFloor)?.isWall)
                .map(([, , edge]) => edge);
              el.setAttribute("aria-description", walls.length ? "Walls on " + walls.join(", ") : "No walls");
            } else {
              el.addEventListener("click", (event) => {
                // The Elements mode takes the click (places or selects); otherwise the tile's properties open.
                const detail = { x, y, z: currentFloor, event, cell: el };
                if (root.dispatchEvent(new CustomEvent("map:tile", { cancelable: true, detail }))) {
                  openTileModal(x, y, currentFloor);
                }
              });
            }
          } else {
            const wall = cellAt(x, y, currentFloor);
            el.className = "maze-editor-wall" + (wall && wall.isWall ? " is-present" : "");
            if (checking) {
              el.disabled = true;
              el.setAttribute("aria-hidden", "true");
            } else {
              el.setAttribute("aria-label", "Toggle wall");
              el.addEventListener("click", () => {
                if (root.dispatchEvent(new CustomEvent("map:wall", { cancelable: true }))) toggleWall(x, y, currentFloor);
              });
            }
          }
          gridEl.appendChild(el);
        }
      }
      if (!checking) {
        updateStatus(analysis);
        root.dispatchEvent(new CustomEvent("map:render"));
      }
    }

    function render() {
      renderFloors();
      renderGrid();
    }

    function toggleWall(x, y, z) {
      saveHistory();
      const cellKey = key(x, y, z);
      const existing = cells[cellKey];
      if (existing && existing.isWall) {
        delete cells[cellKey];
      } else {
        cells[cellKey] = { isTile: false, isWall: true, halfWall: 0 };
      }
      render();
    }

    function hasVictims(tile) {
      return VICTIM_EDGES.some((edge) => tile.victims[edge] && tile.victims[edge] !== "None");
    }

    function isSpecialActive(tile, z) {
      return (
        tile.checkpoint || tile.black || tile.blue || tile.red || tile.speedbump || tile.steps || tile.ramp ||
        (tile.changeFloorTo !== null && tile.changeFloorTo !== undefined && tile.changeFloorTo !== z)
      );
    }

    // Cognitive target ring-configuration sub-modal (mirrors the CMS's
    // CognitiveTargetModalCtrl): 5 independently-colored rings, a live
    // status readout, and "auto-set" buttons that randomize rings until
    // they land on the requested status.
    function openCognitiveModal(initialRings, direction, onApply) {
      const rings = clone(initialRings || emptyRings());
      const sub = document.createElement("div");
      sub.className = "map-editor-modal-backdrop";
      sub.innerHTML =
        '<div class="map-editor-modal" role="dialog" aria-modal="true">' +
        '<div class="map-editor-modal-head"><strong>Ring target \u2014 ' + direction + '</strong><button type="button" data-close>&times;</button></div>' +
        '<div class="map-editor-modal-body" style="grid-template-columns: 1fr;">' +
        '<div class="maze-cognitive-preview" data-preview></div>' +
        '<div data-rings></div>' +
        '<div class="maze-cognitive-quickset">' +
        Object.keys(RINGS.states).concat([RING_OTHER]).map((s) =>
          '<button type="button" class="btn btn-sm" data-autoset="' + s + '">Random ' + s + '</button>'
        ).join("") +
        "</div>" +
        "</div>" +
        '<div class="map-editor-modal-foot"><button type="button" class="btn" data-cancel>Cancel</button><button type="button" class="btn btn-primary" data-save>OK</button></div>' +
        "</div>";
      document.body.appendChild(sub);

      const ringsEl = sub.querySelector("[data-rings]");
      const previewEl = sub.querySelector("[data-preview]");

      function renderRings() {
        ringsEl.innerHTML = RING_KEYS.map((ringKey, idx) =>
          '<div class="maze-ring-row"><span class="maze-ring-label">Ring ' + (idx + 1) + '</span><div class="maze-ring-swatches">' +
          RING_COLORS.map((color) =>
            '<button type="button" class="maze-ring-swatch maze-ring-' + color.toLowerCase() + '"' +
            (rings[ringKey] === color ? ' data-active="true"' : "") +
            ' data-ring="' + ringKey + '" data-color="' + color + '" title="' + color + '"></button>'
          ).join("") + "</div></div>"
        ).join("");
        ringsEl.querySelectorAll("[data-ring]").forEach((btn) => {
          btn.addEventListener("click", () => {
            rings[btn.dataset.ring] = btn.dataset.color;
            renderRings();
            renderPreview();
          });
        });
      }

      function renderPreview() {
        const status = ringStatus(rings);
        previewEl.innerHTML =
          '<div class="maze-ring-chips">' +
          RING_KEYS.map((k) => '<span class="maze-ring-chip maze-ring-' + rings[k].toLowerCase() + '"></span>').join("") +
          '</div><span class="maze-status-pill" style="background:' + statusColor(status) + '">' + status + "</span>";
      }

      function close() { sub.remove(); }
      sub.querySelector("[data-close]").addEventListener("click", close);
      sub.querySelector("[data-cancel]").addEventListener("click", close);
      sub.addEventListener("click", (event) => { if (event.target === sub) close(); });
      sub.querySelectorAll("[data-autoset]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const target = btn.dataset.autoset;
          let attempts = 0;
          do {
            RING_KEYS.forEach((k) => { rings[k] = RING_COLORS[Math.floor(Math.random() * RING_COLORS.length)]; });
            attempts += 1;
          } while (ringStatus(rings) !== target && attempts < 200);
          renderRings();
          renderPreview();
        });
      });
      sub.querySelector("[data-save]").addEventListener("click", () => {
        onApply(rings);
        close();
      });

      renderRings();
      renderPreview();
    }

    function openTileModal(x, y, z) {
      const cellKey = key(x, y, z);
      const tile = clone((cells[cellKey] && cells[cellKey].tile) || emptyTile());
      const entry = leagueType() === "entry";
      const overlay = document.createElement("div");
      overlay.className = "map-editor-modal-backdrop";
      const floorOptions = height() > 1
        ? Array.from({ length: height() }, (_, h) =>
            '<label><input type="radio" name="maze-elevator" value="' + h + '" data-elevator-option' +
            (tile.changeFloorTo === h ? " checked" : "") +
            (h === z ? ' disabled data-no-transition="true"' : "") + '> F' + h +
            (h === z ? " (no transition)" : "") + "</label>"
          ).join("")
        : "";
      const victimHeaderCells = VICTIM_TYPES.map((t) => "<th>" + symbolOf(t) + "</th>").join("");
      const victimRows = VICTIM_EDGES.map((edge) => {
        const cellsHtml = VICTIM_TYPES.map((type) => {
          const checked = tile.victims[edge] === type ? " checked" : "";
          if (hasRings(type)) {
            return '<td><label><input type="radio" name="maze-victim-' + edge + '" value="' + type + '" data-victim-option' + checked + '> ' +
              '<button type="button" class="btn btn-sm" data-cognitive-config="' + edge + '" title="Configure rings">\u2699</button></label></td>';
          }
          return '<td><label><input type="radio" name="maze-victim-' + edge + '" value="' + type + '" data-victim-option' + checked + '> ' +
            symbolOf(type) + "</label></td>";
        }).join("");
        return "<tr><th>" + edge + "</th>" + cellsHtml + "</tr>";
      }).join("");
      const victimSection = !entry
        ? '<fieldset data-victim-fieldset><legend>Victim placement</legend>' +
          '<table class="table table-sm"><thead><tr><th></th>' + victimHeaderCells + "</tr></thead><tbody>" +
          victimRows + "</tbody></table></fieldset>"
        : "";
      overlay.innerHTML =
        '<div class="map-editor-modal" role="dialog" aria-modal="true">' +
        '<div class="map-editor-modal-head"><strong>Tile properties (' + x + ',' + y + ',' + z + ')</strong><button type="button" data-close>&times;</button></div>' +
        '<div class="map-editor-modal-body" style="grid-template-columns: 1fr;">' +
        '<label><input type="checkbox" data-checkpoint data-tile-flag' + (tile.checkpoint ? " checked" : "") + '> Checkpoint</label>' +
        '<label><input type="checkbox" data-black data-tile-flag' + (tile.black ? " checked" : "") + '> Black (obstacle)</label>' +
        '<label><input type="checkbox" data-speedbump data-tile-flag' + (tile.speedbump ? " checked" : "") + '> Speed bump</label>' +
        '<label><input type="checkbox" data-blue data-tile-flag' + (tile.blue ? " checked" : "") + (entry ? ' disabled data-entry-locked="true"' : "") + '> Blue tile</label>' +
        '<label><input type="checkbox" data-red data-tile-flag' + (tile.red ? " checked" : "") + '> Red tile</label>' +
        '<label><input type="checkbox" data-ramp data-tile-flag' + (tile.ramp ? " checked" : "") + (entry ? ' disabled data-entry-locked="true"' : "") + '> Ramp</label>' +
        '<label><input type="checkbox" data-steps data-tile-flag' + (tile.steps ? " checked" : "") + (entry ? ' disabled data-entry-locked="true"' : "") + '> Steps</label>' +
        '<label><input type="checkbox" data-start' + (isStartAt(x, y, z) ? " checked" : "") + '> Start tile</label>' +
        (floorOptions ? '<fieldset><legend>Floor transition</legend>' + floorOptions + "</fieldset>" : "") +
        victimSection +
        "</div>" +
        '<div class="map-editor-modal-foot"><button type="button" class="btn" data-cancel>Cancel</button><button type="button" class="btn btn-primary" data-save>Apply</button></div>' +
        "</div>";
      document.body.appendChild(overlay);

      function readFlagsAndElevator() {
        tile.checkpoint = boolValue(overlay.querySelector("[data-checkpoint]"));
        tile.black = boolValue(overlay.querySelector("[data-black]"));
        tile.speedbump = boolValue(overlay.querySelector("[data-speedbump]"));
        tile.blue = entry ? false : boolValue(overlay.querySelector("[data-blue]"));
        tile.red = boolValue(overlay.querySelector("[data-red]"));
        tile.ramp = entry ? false : boolValue(overlay.querySelector("[data-ramp]"));
        tile.steps = entry ? false : boolValue(overlay.querySelector("[data-steps]"));
        const elevatorInput = overlay.querySelector('input[name="maze-elevator"]:checked');
        tile.changeFloorTo = elevatorInput ? parseInt(elevatorInput.value, 10) : null;
        if (tile.changeFloorTo === z) tile.changeFloorTo = null;
      }

      function updateCognitiveButton(edge) {
        const btn = overlay.querySelector('[data-cognitive-config="' + edge + '"]');
        if (!btn) return;
        const rings = (tile.cognitiveTargets[edge] && tile.cognitiveTargets[edge].rings) || emptyRings();
        btn.style.color = statusColor(ringStatus(rings));
      }

      // Mirrors the CMS's mutual disabling: any special tile property
      // (including an active floor transition) disables victim placement
      // and force-clears it; any placed victim disables the special
      // properties in the other direction (source: `isVictimDisabled`,
      // `hasVictims`, `propertyChanged` in maze_2026.js).
      function refreshModalState() {
        readFlagsAndElevator();
        const disableVictims = isSpecialActive(tile, z);
        if (disableVictims) {
          VICTIM_EDGES.forEach((edge) => {
            tile.victims[edge] = "None";
            tile.cognitiveTargets[edge] = null;
            const noneInput = overlay.querySelector('input[name="maze-victim-' + edge + '"][value="None"]');
            if (noneInput) noneInput.checked = true;
            updateCognitiveButton(edge);
          });
        }
        overlay.querySelectorAll("[data-victim-option]").forEach((input) => { input.disabled = disableVictims; });
        overlay.querySelectorAll("[data-cognitive-config]").forEach((btn) => { btn.disabled = disableVictims; });
        const fieldset = overlay.querySelector("[data-victim-fieldset]");
        if (fieldset) fieldset.style.opacity = disableVictims ? "0.6" : "1";

        const disableFlags = hasVictims(tile);
        overlay.querySelectorAll("[data-tile-flag]").forEach((input) => {
          if (input.hasAttribute("data-entry-locked")) return;
          input.disabled = disableFlags;
        });
        overlay.querySelectorAll("[data-elevator-option]").forEach((input) => {
          if (input.hasAttribute("data-no-transition")) return;
          input.disabled = disableFlags;
        });
      }

      overlay.querySelectorAll("[data-tile-flag], [data-elevator-option]").forEach((input) => {
        input.addEventListener("change", refreshModalState);
      });
      overlay.querySelectorAll("[data-cognitive-config]").forEach((btn) => {
        const edge = btn.dataset.cognitiveConfig;
        updateCognitiveButton(edge);
        btn.addEventListener("click", () => {
          const radio = btn.closest("label").querySelector("input");
          if (radio) radio.checked = true;
          const currentRings = (tile.cognitiveTargets[edge] && tile.cognitiveTargets[edge].rings) || emptyRings();
          openCognitiveModal(currentRings, edge, (newRings) => {
            tile.cognitiveTargets[edge] = { rings: newRings };
            updateCognitiveButton(edge);
          });
        });
      });
      refreshModalState();

      function close() { overlay.remove(); }
      overlay.querySelector("[data-close]").addEventListener("click", close);
      overlay.querySelector("[data-cancel]").addEventListener("click", close);
      overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
      overlay.querySelector("[data-save]").addEventListener("click", () => {
        readFlagsAndElevator();
        if (!entry && !isSpecialActive(tile, z)) {
          VICTIM_EDGES.forEach((edge) => {
            const input = overlay.querySelector('input[name="maze-victim-' + edge + '"]:checked');
            // No matching radio means the tile still carries a legacy
            // (pre-2026) victim value -- preserve it rather than wiping
            // it just because the modal was opened and closed.
            if (input) tile.victims[edge] = input.value;
            if (!hasRings(tile.victims[edge])) tile.cognitiveTargets[edge] = null;
          });
        } else {
          VICTIM_EDGES.forEach((edge) => {
            tile.victims[edge] = "None";
            tile.cognitiveTargets[edge] = null;
          });
        }
        if (tile.black && (tile.checkpoint || tile.steps)) {
          window.alert("A tile can't be both black and checkpoint/steps.");
          return;
        }
        const hasVictim = hasVictims(tile);
        if (isSpecialActive(tile, z) && hasVictim) {
          window.alert(
            "A victim marker can't share a cell with checkpoint/black/steps/speedbump/ramp/blue/red/an active floor transition."
          );
          return;
        }
        saveHistory();
        cells[cellKey] = { isTile: true, isWall: false, tile };
        const startChecked = boolValue(overlay.querySelector("[data-start]"));
        if (startChecked) definition.startTile = { x, y, z };
        else if (isStartAt(x, y, z)) definition.startTile = { x: 0, y: 0, z: 0 };
        close();
        render();
      });
    }

    function estimateMaxScore() {
      let score = 0;
      let checkpoints = 0;
      let victims = 0;
      Object.values(cells).forEach((cell) => {
        if (!cell.tile) return;
        if (cell.tile.checkpoint) checkpoints += 1;
        VICTIM_EDGES.forEach((edge) => { if (cell.tile.victims[edge] !== "None") victims += 1; });
      });
      score = checkpoints * 10 + victims * 30;
      window.alert(
        "Rough estimate (checkpoints \u00d7 10 + victims \u00d7 30, not an authoritative score): " +
        score + " points across " + checkpoints + " checkpoint(s) and " + victims + " victim marker(s)."
      );
    }

    function downloadPng() {
      const w = width();
      const l = length();
      const wallPx = 8;
      const tilePx = 40;
      const totalW = w * tilePx + (w + 1) * wallPx;
      const totalH = l * tilePx + (l + 1) * wallPx;
      const canvas = document.createElement("canvas");
      canvas.width = totalW;
      canvas.height = totalH;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, totalW, totalH);
      for (let ty = 0; ty < l; ty += 1) {
        for (let tx = 0; tx < w; tx += 1) {
          const gx = tx * 2 + 1;
          const gy = ty * 2 + 1;
          const px = wallPx + tx * (tilePx + wallPx);
          const py = wallPx + ty * (tilePx + wallPx);
          const cell = cellAt(gx, gy, currentFloor);
          const tile = cell && cell.tile;
          ctx.fillStyle = tile && tile.black ? "#0f172a" : tile && tile.blue ? "#bfdbfe" : tile && tile.red ? "#fecaca" : "#f8fafc";
          ctx.fillRect(px, py, tilePx, tilePx);
          ctx.strokeStyle = "#94a3b8";
          ctx.strokeRect(px, py, tilePx, tilePx);
          ctx.fillStyle = "#111827";
          ctx.font = "9px sans-serif";
          if (tile && tile.checkpoint) ctx.fillText("CP", px + 2, py + 10);
          if (isStartAt(gx, gy, currentFloor)) ctx.fillText("S", px + 2, py + tilePx - 4);
          [
            { dx: gx, dy: gy - 1, wall: "top" },
            { dx: gx + 1, dy: gy, wall: "right" },
            { dx: gx, dy: gy + 1, wall: "bottom" },
            { dx: gx - 1, dy: gy, wall: "left" },
          ].forEach(({ dx, dy, wall }) => {
            const w2 = cellAt(dx, dy, currentFloor);
            if (!(w2 && w2.isWall)) return;
            ctx.fillStyle = "#0f172a";
            if (wall === "top") ctx.fillRect(px - wallPx, py - wallPx, tilePx + 2 * wallPx, wallPx);
            if (wall === "bottom") ctx.fillRect(px - wallPx, py + tilePx, tilePx + 2 * wallPx, wallPx);
            if (wall === "left") ctx.fillRect(px - wallPx, py - wallPx, wallPx, tilePx + 2 * wallPx);
            if (wall === "right") ctx.fillRect(px + tilePx, py - wallPx, wallPx, tilePx + 2 * wallPx);
          });
        }
      }
      const link = document.createElement("a");
      link.download = (definition.name || "maze-map") + "-F" + currentFloor + ".png";
      link.href = canvas.toDataURL("image/png");
      link.click();
    }

    // The check page shares the grid, but never installs editing shortcuts or save handlers.
    if (checking) {
      window.rcjCourseCheck(root, definition, (floor) => {
        currentFloor = floor;
        renderGrid();
      });
      return;
    }

    root.querySelector("[data-maze-undo]").addEventListener("click", () => {
      if (!undoStack.length) return;
      redoStack.push(snapshot());
      restoreSnapshot(undoStack.pop());
    });
    root.querySelector("[data-maze-redo]").addEventListener("click", () => {
      if (!redoStack.length) return;
      undoStack.push(snapshot());
      restoreSnapshot(redoStack.pop());
    });
    root.querySelector("[data-maze-maxscore]").addEventListener("click", estimateMaxScore);
    root.querySelector("[data-maze-png]").addEventListener("click", downloadPng);

    [inputs.width, inputs.length, inputs.height].forEach((input) => {
      if (!input) return;
      input.addEventListener("change", () => { pruneOutOfBounds(); render(); });
    });
    inputs.leagueTypes.forEach((radio) => radio.addEventListener("change", render));

    function serializeDefinition() {
      return {
        name: inputs.name ? inputs.name.value : definition.name,
        width: width(),
        length: length(),
        height: height(),
        duration: intValue(inputs.duration, definition.duration || 480),
        finished: boolValue(inputs.finished),
        leagueType: leagueType(),
        startTile: definition.startTile,
        cells,
        elements: definition.elements,
      };
    }

    form.addEventListener("submit", () => {
      hiddenInput.value = JSON.stringify(serializeDefinition());
    });

    // What rescue_map_elements.js works with: the live definition, the floor and one undoable edit.
    root.rcjMap = {
      kind: "maze",
      definition: () => Object.assign(definition, { width: width(), length: length(), height: height(), leagueType: leagueType() }),
      floor: () => currentFloor,
      setFloor: (z) => { currentFloor = z; render(); },
      edit,
      serialize: serializeDefinition,
    };

    document.addEventListener("keydown", (event) => {
      if (!root.isConnected || ["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) return;
      const cmd = event.ctrlKey || event.metaKey;
      if (cmd && event.key.toLowerCase() === "z" && !event.shiftKey) { event.preventDefault(); root.querySelector("[data-maze-undo]").click(); }
      else if (cmd && (event.key.toLowerCase() === "y" || (event.key.toLowerCase() === "z" && event.shiftKey))) { event.preventDefault(); root.querySelector("[data-maze-redo]").click(); }
    });

    if (inputs.height) inputs.height.value = definition.height;
    inputs.leagueTypes.forEach((radio) => { radio.checked = radio.value === definition.leagueType; });
    render();
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-maze-editor]").forEach(init);
  });
})();
