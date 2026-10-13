/**
 * Interactive tile-by-tile judge scoring UI for Rescue Maze runs.
 *
 * Records raw scoring events (terrain items scored per tile, per-edge
 * victim rescues + kit counts, a per-tile "linear vs floating" judge
 * toggle, one run-wide LoP count, misidentification count, exit-bonus
 * flag) as the judge works through the maze, then serializes them into
 * the hidden `judge_log_json` field on submit. The server
 * (rescue.judging_maze) recomputes the authoritative score from this raw
 * log via rescue.judging.calculate_maze_score -- this file does NOT
 * reimplement the scoring formula (no live score preview, same accepted
 * v1 tradeoff as rescue_judge_line.js).
 *
 * Tile order mirrors rescue.judging_maze._ordered_scoring_tiles: every
 * `isTile` cell in the map definition, sorted by cell key.
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-maze-judge]");
  if (!root) return;

  const mapDefinition = JSON.parse(document.getElementById("map-definition-data").textContent);
  const savedLog = JSON.parse(document.getElementById("judge-log-data").textContent) || {};
  const VICTIM_EDGES = ["top", "right", "bottom", "left"];

  // Mirrors rescue.constants.RESCUE_MAZE_COGNITIVE_COLOR_VALUES /
  // _STATUS_BY_TOTAL -- display-only (the server independently derives
  // the authoritative status from the same static map data on submit).
  const RING_VALUES = { K: -2, R: -1, Y: 0, G: 1, B: 2 };
  const RING_KEYS = ["ring1", "ring2", "ring3", "ring4", "ring5"];
  function cognitiveStatus(rings) {
    if (!rings) return "dummy";
    let total = 0;
    for (const k of RING_KEYS) total += RING_VALUES[rings[k]] ?? 0;
    if (total === 2) return "harmed";
    if (total === 1) return "stable";
    if (total === 0) return "unharmed";
    return "dummy";
  }

  const MAX_KITS = { PHI: 2, PSI: 1, OMEGA: 0 };

  const cells = Object.entries(mapDefinition.cells || {})
    .filter(([, cell]) => cell.isTile && cell.tile)
    .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));

  const savedTiles = savedLog.tiles || {};

  function terrainToggles(key, tile) {
    const events = savedTiles[key] || {};
    const parts = [];
    const toggle = (item, label, eventKey) => {
      const checked = events[eventKey] ? "checked" : "";
      parts.push(`<label class="form-check form-check-inline">
        <input type="checkbox" class="form-check-input" data-terrain data-tile-key="${key}" data-event="${eventKey}" ${checked}>
        <span class="form-check-label">${label}</span>
      </label>`);
    };
    if (tile.checkpoint) toggle("checkpoint", "Checkpoint", "scored_checkpoint");
    if (tile.speedbump) toggle("speedbump", "Speed bump", "scored_speedbump");
    if (tile.ramp) toggle("ramp", "Ramp", "scored_ramp");
    if (tile.steps) toggle("steps", "Steps", "scored_steps");
    if (tile.blue) {
      const visits = events.blue_visits || 0;
      parts.push(`<label class="d-inline-flex align-items-center gap-1">
        Blue visits
        <input type="number" min="0" class="form-control form-control-sm" style="width:4rem" data-blue-visits data-tile-key="${key}" value="${visits}">
      </label>`);
    }
    return parts.join(" ") || '<span class="muted">&mdash;</span>';
  }

  function victimControls(key, tile) {
    const events = savedTiles[key] || {};
    const scoredVictims = events.scored_victims || {};
    const rescueKits = events.rescue_kits || {};
    const parts = [];
    for (const edge of VICTIM_EDGES) {
      const victimType = (tile.victims || {})[edge] || "None";
      if (victimType === "None") continue;
      let label = victimType;
      let maxKits = MAX_KITS[victimType] ?? 0;
      if (victimType === "Cognitive") {
        const rings = ((tile.cognitiveTargets || {})[edge] || {}).rings;
        label = `Cognitive (${cognitiveStatus(rings)})`;
        maxKits = 2;
      }
      const checked = scoredVictims[edge] ? "checked" : "";
      const kits = rescueKits[edge] || 0;
      parts.push(`<div class="mb-1">
        <label class="form-check form-check-inline">
          <input type="checkbox" class="form-check-input" data-victim-rescued data-tile-key="${key}" data-edge="${edge}" ${checked}>
          <span class="form-check-label">${edge}: ${label} rescued</span>
        </label>
        <label class="d-inline-flex align-items-center gap-1">
          Kits
          <input type="number" min="0" max="${maxKits}" class="form-control form-control-sm" style="width:3.5rem" data-victim-kits data-tile-key="${key}" data-edge="${edge}" value="${kits}">
        </label>
        <label class="form-check form-check-inline">
          <input type="checkbox" class="form-check-input" data-tile-linear data-tile-key="${key}" ${events.is_linear ? "checked" : ""}>
          <span class="form-check-label">Linear (vs. floating)</span>
        </label>
      </div>`);
    }
    return parts.join("") || '<span class="muted">&mdash;</span>';
  }

  const tbody = root.querySelector("[data-tiles-body]");
  cells.forEach(([key, cell]) => {
    const tile = cell.tile;
    const row = document.createElement("tr");
    row.innerHTML = `<td>${key}</td><td>${terrainToggles(key, tile)}</td><td>${victimControls(key, tile)}</td>`;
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
    root.querySelectorAll("[data-tile-linear]").forEach((cb) => {
      if (cb.checked) ensure(cb.dataset.tileKey).is_linear = true;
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
