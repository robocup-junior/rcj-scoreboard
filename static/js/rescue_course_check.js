/**
 * The checklist of one saved course. The server keeps the ticks (who, when) for everyone checking
 * the map; this draws them over the editor's read-only grid, one floor at a time, ticks a tile
 * at once and saves it, and asks the server again when the window gets focus back.
 */
window.rcjCourseCheck = function (root, state, renderFloor) {
  "use strict";

  const count = root.querySelector("[data-check-count]");
  const progress = root.querySelector("progress");
  const reset = root.querySelector("[data-check-reset]");
  const floors = root.querySelector("[data-check-floors]");
  const info = root.querySelector("[data-tick-info]");
  const markReady = root.querySelector("[data-mark-ready]");
  const total = state.tiles.length;
  if (!total) {
    count.textContent = "This map has no tiles to check.";
    return;
  }
  root.querySelector("[data-check-controls]").hidden = false;
  progress.max = total;

  let ticks = { ...state.ticks };
  let pending = 0; // saves not answered yet: their answers are not drawn over a newer tap

  function tileLabel(key) {
    const [x, y, z] = key.split(",").map(Number);
    return "F" + z + " · Row " + (y + 1) + ", column " + (x + 1);
  }

  function whenText(iso) {
    const when = new Date(iso);
    return window.RCJLocalTime.stamp(when) + " " + window.RCJLocalTime.zone(when);
  }

  function tickText(key) {
    const tick = ticks[key];
    return tileLabel(key) + (tick
      ? ", ticked by " + tick.by.name + ", " + whenText(tick.at)
      : ", not ticked");
  }

  function paint(tile) {
    const key = tile.dataset.checkTile;
    tile.dataset.mark = ticks[key] ? "ticked" : "unchecked";
    tile.title = tickText(key);
    tile.setAttribute("aria-label", tile.title);
  }

  function showFloor(z) {
    renderFloor(z);
    root.querySelectorAll("[data-check-tile]").forEach(paint);
    Array.from(floors.children).forEach((button, index) => {
      button.setAttribute("aria-pressed", index === z);
    });
  }

  function summarize() {
    const done = Object.keys(ticks).length;
    progress.value = done;
    count.textContent = done === total ? "All " + total + " tiles ticked" : done + " of " + total + " ticked";
    reset.disabled = !done;
    if (markReady) markReady.hidden = done !== total || state.mustFix > 0;
  }

  function show() {
    root.querySelectorAll("[data-check-tile]").forEach(paint);
    summarize();
  }

  async function ask(method, body) {
    const csrf = root.querySelector("[name=csrfmiddlewaretoken]").value;
    const response = await fetch(root.dataset.tickUrl, {
      method,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf },
      body: body && JSON.stringify(body),
    });
    if (!response.ok) throw new Error(response.status);
    return response.json();
  }

  function take(answer) {
    if (String(answer.ready ? 1 : 0) !== root.dataset.ready) {
      window.location.reload(); // someone marked the map ready, or back to draft
      return;
    }
    ticks = answer.ticks;
    show();
  }

  let queue = Promise.resolve(); // one save at a time, so the server sees the taps in order
  function save(tiles, ticked) {
    tiles.forEach(key => { if (ticked) ticks[key] = ticks[key] || { by: { name: "you" }, at: new Date().toISOString() }; else delete ticks[key]; });
    show();
    pending += 1;
    queue = queue.then(() => ask("POST", { tiles, ticked })).then(answer => {
      pending -= 1;
      if (!pending) take(answer);
    }, () => {
      pending -= 1;
      info.textContent = "Could not save the tick. Showing what is saved.";
      refresh();
    });
  }

  async function refresh() {
    if (pending) return;
    try {
      const answer = await ask("GET");
      if (!pending) take(answer);
    } catch {
      // Offline for a moment: the ticks on screen stay until the next focus.
    }
  }

  if (state.floors > 1) {
    for (let z = 0; z < state.floors; z++) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm";
      button.textContent = "Floor " + z;
      button.addEventListener("click", () => showFloor(z));
      floors.append(button);
    }
  }
  root.addEventListener("click", event => {
    const tile = event.target.closest("[data-check-tile]");
    if (!tile) return;
    const key = tile.dataset.checkTile;
    save([key], !ticks[key]);
    info.textContent = tickText(key);
  });
  root.addEventListener("focusin", event => {
    const tile = event.target.closest("[data-check-tile]");
    if (tile) info.textContent = tickText(tile.dataset.checkTile);
  });
  reset.addEventListener("click", () => {
    window.rcjConfirm("Remove every tick on every floor of this course?", () => save(Object.keys(ticks), false),
      "Reset", { danger: true, anchor: reset });
  });
  window.addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  showFloor(0);
  summarize();
};
