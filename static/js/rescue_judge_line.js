/**
 * Interactive tile-by-tile judge scoring UI for Rescue Line runs.
 *
 * Records raw scoring events (which items were scored at each path
 * position, LoP counts, victim-evacuation order, exit-bonus/showed-up
 * flags) as the judge works through the run, then serializes them into
 * the hidden `judge_log_json` field on submit. The server
 * (rescue.judging_line) recomputes the authoritative score from this raw
 * log with the stage's rule set (rescue.rules) -- this file does NOT
 * reimplement the scoring formula; there is no live client-side score
 * preview by design.
 *
 * The path rows come from the server (rescue.rules.adapters.line.
 * build_line_path_tiles): one row per path index, so a tile the path
 * crosses twice is scored once per visit. The payload's `tiles` maps a
 * path index to the list of item names scored there.
 */
(function () {
  "use strict";

  const root = document.querySelector("[data-line-judge]");
  if (!root) return;

  const pathTiles = JSON.parse(document.getElementById("path-tiles-data").textContent) || [];
  const savedLog = JSON.parse(document.getElementById("judge-log-data").textContent) || {};
  const checkpointCount = parseInt(root.dataset.checkpointCount || "0", 10);
  const maxVictims = {
    LIVE: parseInt(root.dataset.maxLiveVictims || "0", 10),
    DEAD: parseInt(root.dataset.maxDeadVictims || "0", 10),
  };

  // path index -> scored item names, seeded from the saved judge_log (resume).
  const savedTiles = savedLog.tiles && typeof savedLog.tiles === "object" ? savedLog.tiles : {};
  function savedScored(index) {
    const names = savedTiles[String(index)];
    return new Set(Array.isArray(names) ? names : []);
  }

  const ITEM_LABELS = {
    checkpoint: gettext("Checkpoint"),
    gap: gettext("Gap"),
    intersection: gettext("Intersection"),
    seesaw: gettext("Seesaw"),
    obstacle: gettext("Obstacle"),
    speedbump: gettext("Speed bump"),
    ramp: gettext("Ramp"),
  };

  function itemLabel(it) {
    const label = ITEM_LABELS[it.item] || it.item;
    if (["intersection", "seesaw", "obstacle"].includes(it.item) && it.count > 1) {
      return `${label} (\u00d7${it.count})`;
    }
    return label;
  }

  // Rows are built from DOM nodes: text goes in with textContent and values with .value or setAttribute,
  // never through innerHTML, so nothing from the map, the rule set or the saved log is read as markup.
  // el(tag, attrs, ...children): a child is a node or text.
  const el = window.rcj.el;
  // A saved count as a whole number of at least 0 (the log is judge input).
  const count = (value) => Math.max(0, parseInt(value, 10) || 0);

  // --- Render the path table: one row per path index. ---
  const tbody = root.querySelector("[data-tiles-body]");
  pathTiles.forEach((entry) => {
    const scored = savedScored(entry.index);
    const isCheckpoint = entry.items.some((it) => it.item === "checkpoint");

    const cells = entry.items.map((it) => {
      const box = el("input", { type: "checkbox", class: "form-check-input", "data-tile-item": true, "data-path-index": entry.index, "data-item": it.item });
      box.checked = scored.has(it.item);
      return el("label", { class: "form-check form-check-inline" }, box, el("span", { class: "form-check-label" }, itemLabel(it)));
    });

    tbody.appendChild(
      el(
        "tr",
        {},
        el("td", {}, String(entry.index + 1)),
        el("td", {}, (isCheckpoint ? "\u{1F3C1} " : "") + (entry.key || "\u2014")),
        el("td", {}, ...(cells.length ? cells : [el("span", { class: "muted" }, "\u2014")])),
      ),
    );
  });

  // --- LoPs row: one number input per checkpoint segment. ---
  const lopsRow = root.querySelector("[data-lops-row]");
  const savedLops = Array.isArray(savedLog.LoPs) ? savedLog.LoPs : [];
  for (let i = 0; i <= checkpointCount; i++) {
    const input = el("input", { type: "number", min: 0, class: "form-control form-control-sm", style: "width:4.5rem", "data-lop-input": true });
    input.value = count(savedLops[i]);
    lopsRow.appendChild(
      el("div", { class: "d-flex flex-column align-items-center" }, el("label", { class: "form-label mb-0", style: "font-size:.75rem" }, interpolate(gettext("Seg. %(number)s"), { number: i + 1 }, true)), input),
    );
  }

  // --- exitBonus / showedUp toggles, resumed from saved log. ---
  root.querySelector("[data-exit-bonus]").checked = !!savedLog.exitBonus;
  root.querySelector("[data-showed-up]").checked = !!savedLog.showedUp;

  // --- Victim evacuation order builder (capped at the map's victim counts,
  // same as the server and the source UI's addVictim). ---
  const rescueOrderList = root.querySelector("[data-rescue-order-list]");
  const VICTIM_TYPES = ["LIVE", "DEAD"], ZONE_TYPES = ["RED", "GREEN"];
  const RESCUE_LABELS = {
    LIVE: { RED: gettext("LIVE \u00b7 RED zone"), GREEN: gettext("LIVE \u00b7 GREEN zone") },
    DEAD: { RED: gettext("DEAD \u00b7 RED zone"), GREEN: gettext("DEAD \u00b7 GREEN zone") },
  };
  let rescueOrder = (Array.isArray(savedLog.rescueOrder) ? savedLog.rescueOrder : []).filter(
    (entry) => entry && VICTIM_TYPES.includes(entry.victimType) && ZONE_TYPES.includes(entry.zoneType),
  );

  function countVictims(victimType) {
    return rescueOrder.filter((entry) => entry.victimType === victimType).length;
  }

  function renderRescueOrder() {
    rescueOrderList.replaceChildren();
    rescueOrder.forEach((entry, i) => {
      rescueOrderList.appendChild(
        el(
          "li",
          { class: "d-flex justify-content-between align-items-center mb-1" },
          el("span", {}, RESCUE_LABELS[entry.victimType][entry.zoneType]),
          el("button", { type: "button", class: "btn btn-sm btn-outline-danger", "data-remove-rescue": i }, pgettext("button", "Remove")),
        ),
      );
    });
  }
  renderRescueOrder();

  root.querySelector("[data-add-rescue]").addEventListener("click", () => {
    // Victim and zone are single pick lists.
    const victimType = root.querySelector("[data-victim-type] input:checked").value;
    const zoneType = root.querySelector("[data-zone-type] input:checked").value;
    if (countVictims(victimType) >= (maxVictims[victimType] || 0)) return;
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
      const index = checkbox.dataset.pathIndex;
      if (!tilesPayload[index]) tilesPayload[index] = [];
      tilesPayload[index].push(checkbox.dataset.item);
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
