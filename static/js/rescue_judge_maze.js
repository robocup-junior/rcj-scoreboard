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
  const EDGE_NAMES = {
    top: pgettext("tile edge", "top"),
    right: pgettext("tile edge", "right"),
    bottom: pgettext("tile edge", "bottom"),
    left: pgettext("tile edge", "left"),
  };

  // The rescue kits a victim of each state may take (rule 4.4.6): display only, the server
  // applies the graph's own cap.
  const MAX_KITS_BY_STATE = { harmed: 2, stable: 1, unharmed: 0 };

  const cells = Object.entries(mapDefinition.cells || {})
    .filter(([, cell]) => cell.isTile && cell.tile)
    .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));

  // Every row is built from DOM nodes: text goes in with textContent and values with .value or
  // setAttribute, never through innerHTML, so a cell key, a type name or a number saved in the log
  // is never read as markup. el(tag, attrs, ...children): a child is a node or text.
  const el = window.rcj.el;
  // A saved count as a whole number of at least 0 (the log is judge input).
  const count = (value) => Math.max(0, parseInt(value, 10) || 0);

  const savedTiles = savedLog.tiles && typeof savedLog.tiles === "object" ? savedLog.tiles : {};
  const none = () => el("span", { class: "muted" }, "\u2014");

  function terrainToggles(key, tile) {
    const events = savedTiles[key] || {};
    const parts = [];
    const toggle = (label, eventKey) => {
      const box = el("input", { type: "checkbox", class: "form-check-input", "data-terrain": true, "data-tile-key": key, "data-event": eventKey });
      box.checked = !!events[eventKey];
      parts.push(el("label", { class: "form-check form-check-inline" }, box, el("span", { class: "form-check-label" }, label)));
    };
    if (tile.checkpoint) toggle(gettext("Checkpoint"), "scored_checkpoint");
    if (tile.speedbump) toggle(gettext("Speed bump"), "scored_speedbump");
    if (tile.ramp) toggle(gettext("Ramp"), "scored_ramp");
    if (tile.steps) toggle(gettext("Steps"), "scored_steps");
    if (tile.blue) {
      const input = el("input", { type: "number", min: 0, class: "form-control form-control-sm", style: "width:4rem", "data-blue-visits": true, "data-tile-key": key });
      input.value = count(events.blue_visits);
      parts.push(el("label", { class: "d-inline-flex align-items-center gap-1" }, gettext("Blue visits"), input));
    }
    return parts.length ? parts : [none()];
  }

  function victimControls(key, tile, linear) {
    const events = savedTiles[key] || {};
    const scoredVictims = events.scored_victims && typeof events.scored_victims === "object" ? events.scored_victims : {};
    const rescueKits = events.rescue_kits && typeof events.rescue_kits === "object" ? events.rescue_kits : {};
    const parts = [];
    for (const edge of VICTIM_EDGES) {
      const victimType = (tile.victims || {})[edge] || "None"; // not translated
      if (victimType === "None") continue; // not translated
      // The editor definition's victimInfo (rescue.maps.legacy_editor) names the type and its state.
      const info = (tile.victimInfo || {})[edge] || {};
      const label = (info.name || victimType) + (info.state ? ` (${info.state})` : "");
      const maxKits = MAX_KITS_BY_STATE[info.state] ?? 0;
      const rescued = el("input", { type: "checkbox", class: "form-check-input", "data-victim-rescued": true, "data-tile-key": key, "data-edge": edge });
      rescued.checked = !!scoredVictims[edge];
      const kits = el("input", { type: "number", min: 0, max: maxKits, class: "form-control form-control-sm", style: "width:3.5rem", "data-victim-kits": true, "data-tile-key": key, "data-edge": edge });
      kits.value = count(rescueKits[edge]);
      parts.push(
        el(
          "div",
          { class: "mb-1" },
          el("label", { class: "form-check form-check-inline" }, rescued, el("span", { class: "form-check-label" }, interpolate(gettext("%(edge)s: %(victim)s rescued"), { edge: EDGE_NAMES[edge], victim: label }, true))),
          el("label", { class: "d-inline-flex align-items-center gap-1" }, gettext("Kits"), kits),
          el("span", { class: "pill mute", "data-tile-type": true }, linear ? gettext("Linear tile") : gettext("Floating tile")),
        ),
      );
    }
    return parts.length ? parts : [none()];
  }

  const tbody = root.querySelector("[data-tiles-body]");
  cells.forEach(([key, cell]) => {
    const tile = cell.tile;
    tbody.appendChild(
      el("tr", {}, el("td", {}, key), el("td", {}, ...terrainToggles(key, tile)), el("td", {}, ...victimControls(key, tile, cell.isLinear))),
    );
  });

  root.querySelector("[data-lops-input]").value = count(savedLog.LoPs);
  root.querySelector("[data-misidentification-input]").value = count(savedLog.misidentification);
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
