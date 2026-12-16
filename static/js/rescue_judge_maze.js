/**
 * Interactive tile-by-tile judge scoring UI for Rescue Maze runs.
 *
 * Records raw scoring events (terrain items scored per tile, per-edge
 * victim rescues + kit counts, a per-tile "linear vs floating" judge
 * toggle, one run-wide LoP count, misidentification count, exit-bonus
 * flag) as the judge works through the maze, then serializes them into
 * the hidden `judge_log_json` field on submit. The server
 * (rescue.judging_maze) recomputes the authoritative score from this raw
 * log with the stage's rule set (rescue.rules) -- this file does NOT
 * reimplement the scoring formula (no live score preview, same accepted
 * v1 tradeoff as rescue_judge_line.js).
 *
 * Tile order mirrors rescue.rules.adapters.maze.ordered_scoring_tiles: every
 * `isTile` cell in the map definition, sorted by cell key.
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-maze-judge]");
  if (!root) return;

  const mapDefinition = JSON.parse(document.getElementById("map-definition-data").textContent);
  const savedLog = JSON.parse(document.getElementById("judge-log-data").textContent) || {};
  const VICTIM_EDGES = ["top", "right", "bottom", "left"];

  // The rescue kits a victim of each state may take (rule 4.4.6): display only, the server
  // applies the graph's own cap.
  const MAX_KITS_BY_STATE = { harmed: 2, stable: 1, unharmed: 0 };

  const cells = Object.entries(mapDefinition.cells || {})
    .filter(([, cell]) => cell.isTile && cell.tile)
    .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));

  // Cell keys, type names and states are free text from the map definition: never markup.
  const esc = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

  const savedTiles = savedLog.tiles || {};

  function terrainToggles(key, tile) {
    const events = savedTiles[key] || {};
    const parts = [];
    const toggle = (label, eventKey) => {
      const checked = events[eventKey] ? "checked" : "";
      parts.push(`<label class="form-check form-check-inline">
        <input type="checkbox" class="form-check-input" data-terrain data-tile-key="${esc(key)}" data-event="${eventKey}" ${checked}>
        <span class="form-check-label">${label}</span>
      </label>`);
    };
    if (tile.checkpoint) toggle("Checkpoint", "scored_checkpoint");
    if (tile.speedbump) toggle("Speed bump", "scored_speedbump");
    if (tile.ramp) toggle("Ramp", "scored_ramp");
    if (tile.steps) toggle("Steps", "scored_steps");
    if (tile.blue) {
      const visits = events.blue_visits || 0;
      parts.push(`<label class="d-inline-flex align-items-center gap-1">
        Blue visits
        <input type="number" min="0" class="form-control form-control-sm" style="width:4rem" data-blue-visits data-tile-key="${esc(key)}" value="${visits}">
      </label>`);
    }
    return parts.join(" ") || '<span class="muted">&mdash;</span>';
  }

  function victimControls(key, tile, linear) {
    const events = savedTiles[key] || {};
    const scoredVictims = events.scored_victims || {};
    const rescueKits = events.rescue_kits || {};
    const parts = [];
    for (const edge of VICTIM_EDGES) {
      const victimType = (tile.victims || {})[edge] || "None";
      if (victimType === "None") continue;
      // The editor definition's victimInfo (rescue.maps.legacy_editor) names the type and its state.
      const info = (tile.victimInfo || {})[edge] || {};
      const label = (info.name || victimType) + (info.state ? ` (${info.state})` : "");
      const maxKits = MAX_KITS_BY_STATE[info.state] ?? 0;
      const checked = scoredVictims[edge] ? "checked" : "";
      const kits = rescueKits[edge] || 0;
      parts.push(`<div class="mb-1">
        <label class="form-check form-check-inline">
          <input type="checkbox" class="form-check-input" data-victim-rescued data-tile-key="${esc(key)}" data-edge="${esc(edge)}" ${checked}>
          <span class="form-check-label">${esc(edge)}: ${esc(label)} rescued</span>
        </label>
        <label class="d-inline-flex align-items-center gap-1">
          Kits
          <input type="number" min="0" max="${maxKits}" class="form-control form-control-sm" style="width:3.5rem" data-victim-kits data-tile-key="${esc(key)}" data-edge="${esc(edge)}" value="${kits}">
        </label>
        <span class="pill mute" data-tile-type>${linear ? "Linear tile" : "Floating tile"}</span>
      </div>`);
    }
    return parts.join("") || '<span class="muted">&mdash;</span>';
  }

  const tbody = root.querySelector("[data-tiles-body]");
  cells.forEach(([key, cell]) => {
    const tile = cell.tile;
    const row = document.createElement("tr");
    row.innerHTML = `<td>${esc(key)}</td><td>${terrainToggles(key, tile)}</td><td>${victimControls(key, tile, cell.isLinear)}</td>`;
    tbody.appendChild(row);
  });

  root.querySelector("[data-lops-input]").value = savedLog.LoPs || 0;
  root.querySelector("[data-misidentification-input]").value = savedLog.misidentification || 0;
  root.querySelector("[data-exit-bonus]").checked = !!savedLog.exitBonus;

  root.querySelector("[data-maze-judge-form]").addEventListener("submit", () => {
    const tilesPayload = {};
    const ensure = (key) => (tilesPayload[key] = tilesPayload[key] || {});

    root.querySelectorAll("[data-terrain]").forEach((cb) => {
      if (!cb.checked) return;
      ensure(cb.dataset.tileKey)[cb.dataset.event] = true;
    });
    root.querySelectorAll("[data-blue-visits]").forEach((input) => {
      const v = parseInt(input.value, 10) || 0;
      if (v > 0) ensure(input.dataset.tileKey).blue_visits = v;
    });
    root.querySelectorAll("[data-victim-rescued]").forEach((cb) => {
      if (!cb.checked) return;
      const entry = ensure(cb.dataset.tileKey);
      entry.scored_victims = entry.scored_victims || {};
      entry.scored_victims[cb.dataset.edge] = true;
    });
    root.querySelectorAll("[data-victim-kits]").forEach((input) => {
      const v = parseInt(input.value, 10) || 0;
      if (v > 0) {
        const entry = ensure(input.dataset.tileKey);
        entry.rescue_kits = entry.rescue_kits || {};
        entry.rescue_kits[input.dataset.edge] = v;
      }
    });

    const payload = {
      tiles: tilesPayload,
      LoPs: parseInt(root.querySelector("[data-lops-input]").value, 10) || 0,
      misidentification: parseInt(root.querySelector("[data-misidentification-input]").value, 10) || 0,
      exitBonus: root.querySelector("[data-exit-bonus]").checked,
    };

    root.querySelector("[data-judge-log-input]").value = JSON.stringify(payload);
  });
})();
