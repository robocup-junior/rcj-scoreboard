/**
 * Interactive tile-by-tile judge scoring UI for Rescue Line runs.
 *
 * Records raw scoring events (which tiles had which scored items, LoP
 * counts, victim-evacuation order, exit-bonus/showed-up flags) as the
 * judge works through the run, then serializes them into the hidden
 * `judge_log_json` field on submit. The server (rescue.judging_line)
 * recomputes the authoritative score from this raw log via
 * rescue.judging.calculate_line_score -- this file does NOT reimplement
 * the scoring formula; there is no live client-side score preview by
 * design (see rescue/judging_line.py's module docstring / the migration
 * plan's judge-scoring assignment for why that's an accepted v1 tradeoff).
 *
 * Tile ordering mirrors rescue.judging_line._ordered_scoring_tiles:
 * every tile with a non-empty `index` array, sorted by `index[0]`.
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-line-judge]");
  if (!root) return;

  const mapDefinition = JSON.parse(document.getElementById("map-definition-data").textContent);
  const savedLog = JSON.parse(document.getElementById("judge-log-data").textContent) || {};
  const checkpointCount = parseInt(root.dataset.checkpointCount || "0", 10);

  // --- Ordered tile list (path order), same rule as the server's
  // _ordered_scoring_tiles: only tiles with a non-empty `index`. ---
  const tiles = Object.entries(mapDefinition.tiles || {})
    .map(([key, tile]) => ({ key, tile, order: (tile.index && tile.index[0]) }))
    .filter((entry) => entry.order !== undefined && entry.order !== null)
    .sort((a, b) => a.order - b.order);

  // key -> Set of scored item names, seeded from the saved judge_log (resume).
  const scoredByTile = {};
  const savedTiles = savedLog.tiles || {};
  for (const key of Object.keys(savedTiles)) {
    scoredByTile[key] = new Set((savedTiles[key] || []).map((entry) => entry.item));
  }

  // --- Available item toggles per tile, derived from its static definition. ---
  function availableItems(tile) {
    const items = [];
    if (tile.checkPoint) items.push({ item: "checkpoint", label: "Checkpoint" });
    const tileType = tile.tileType || {};
    if ((tileType.gaps || 0) > 0) items.push({ item: "gap", label: "Gap" });
    if ((tileType.intersections || 0) > 0) {
      items.push({ item: "intersection", label: `Intersection (\u00d7${tileType.intersections})`, count: tileType.intersections });
    }
    if ((tileType.seesaw || 0) > 0) {
      items.push({ item: "seesaw", label: `Seesaw (\u00d7${tileType.seesaw})`, count: tileType.seesaw });
    }
    const tileItems = tile.items || {};
    if ((tileItems.obstacles || 0) > 0) {
      items.push({ item: "obstacle", label: `Obstacle (\u00d7${tileItems.obstacles})`, count: tileItems.obstacles });
    }
    if ((tileItems.speedbumps || 0) > 0) items.push({ item: "speedbump", label: "Speed bump" });
    if (tileItems.rampPoints) items.push({ item: "ramp", label: "Ramp", count: 1 });
    return items;
  }

  // --- Render the tile table. ---
  const tbody = root.querySelector("[data-tiles-body]");
  tiles.forEach((entry, i) => {
    const row = document.createElement("tr");
    const items = availableItems(entry.tile);
    const scored = scoredByTile[entry.key] || new Set();

    const cells = items
      .map((it) => {
        const checked = scored.has(it.item) ? "checked" : "";
        return `<label class="form-check form-check-inline">
          <input type="checkbox" class="form-check-input" data-tile-item data-tile-key="${entry.key}" data-item="${it.item}" data-count="${it.count || ""}" ${checked}>
          <span class="form-check-label">${it.label}</span>
        </label>`;
      })
      .join(" ");

    row.innerHTML = `<td>${i + 1}</td><td>${entry.tile.checkPoint ? "\u{1F3C1} " : ""}${entry.key}</td><td>${cells || '<span class="muted">&mdash;</span>'}</td>`;
    tbody.appendChild(row);
  });

  // --- LoPs row: one number input per checkpoint segment. ---
  const lopsRow = root.querySelector("[data-lops-row]");
  const savedLops = Array.isArray(savedLog.LoPs) ? savedLog.LoPs : [];
  for (let i = 0; i <= checkpointCount; i++) {
    const wrap = document.createElement("div");
    wrap.className = "d-flex flex-column align-items-center";
    wrap.innerHTML = `<label class="form-label mb-0" style="font-size:.75rem">Seg. ${i + 1}</label>
      <input type="number" min="0" class="form-control form-control-sm" style="width:4.5rem" data-lop-input value="${savedLops[i] || 0}">`;
    lopsRow.appendChild(wrap);
  }

  // --- exitBonus / showedUp toggles, resumed from saved log. ---
  root.querySelector("[data-exit-bonus]").checked = !!savedLog.exitBonus;
  root.querySelector("[data-showed-up]").checked = !!savedLog.showedUp;

  // --- Victim evacuation order builder. ---
  const rescueOrderList = root.querySelector("[data-rescue-order-list]");
  let rescueOrder = Array.isArray(savedLog.rescueOrder) ? savedLog.rescueOrder.slice() : [];

  function renderRescueOrder() {
    rescueOrderList.innerHTML = "";
    rescueOrder.forEach((entry, i) => {
      const li = document.createElement("li");
      li.className = "d-flex justify-content-between align-items-center mb-1";
      li.innerHTML = `<span>${entry.victimType} &middot; ${entry.zoneType} zone</span>
        <button type="button" class="btn btn-sm btn-outline-danger" data-remove-rescue="${i}">Remove</button>`;
      rescueOrderList.appendChild(li);
    });
  }
  renderRescueOrder();

  root.querySelector("[data-add-rescue]").addEventListener("click", () => {
    const victimType = root.querySelector("[data-victim-type]").value;
    const zoneType = root.querySelector("[data-zone-type]").value;
    rescueOrder.push({ victimType, zoneType });
    renderRescueOrder();
  });

  rescueOrderList.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-remove-rescue]");
    if (!btn) return;
    rescueOrder.splice(parseInt(btn.dataset.removeRescue, 10), 1);
    renderRescueOrder();
  });

  // --- Serialize on submit. ---
  root.querySelector("[data-line-judge-form]").addEventListener("submit", () => {
    const tilesPayload = {};
    root.querySelectorAll("[data-tile-item]").forEach((checkbox) => {
      if (!checkbox.checked) return;
      const key = checkbox.dataset.tileKey;
      const entry = { item: checkbox.dataset.item, scored: 1 };
      if (checkbox.dataset.count) entry.count = parseInt(checkbox.dataset.count, 10);
      if (!tilesPayload[key]) tilesPayload[key] = [];
      tilesPayload[key].push(entry);
    });

    const lops = Array.from(root.querySelectorAll("[data-lop-input]")).map((input) =>
      Math.max(parseInt(input.value, 10) || 0, 0)
    );

    const payload = {
      tiles: tilesPayload,
      LoPs: lops,
      rescueOrder: rescueOrder,
      exitBonus: root.querySelector("[data-exit-bonus]").checked,
      showedUp: root.querySelector("[data-showed-up]").checked,
    };

    root.querySelector("[data-judge-log-input]").value = JSON.stringify(payload);
  });
})();
