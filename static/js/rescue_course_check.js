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
    return "F" + (z + 1) + " · Row " + (y + 1) + ", column " + (x + 1);
  }

  function tickText(key) {
    const tick = ticks[key];
    return tileLabel(key) + (tick
      ? ", ticked by " + tick.by.name + ", " + window.RCJLocalTime.whenText(tick.at)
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
    queue = queue.then(() => rcj.api.post(root.dataset.tickUrl, { tiles, ticked })).then(answer => {
      pending -= 1;
      if (answer.ok) {
        if (!pending) take(answer.body);
        return;
      }
      info.textContent = "Could not save the tick. Showing what is saved.";
      refresh();
    });
  }

  async function refresh() {
    if (pending) return;
    const answer = await rcj.api.get(root.dataset.tickUrl);
    // Offline for a moment: the ticks on screen stay until the next focus.
    if (answer.ok && !pending) take(answer.body);
  }

  if (state.floors > 1) {
    for (let z = 0; z < state.floors; z++) {
      floors.append(rcj.el("button", { type: "button", class: "btn btn-sm", onclick: () => showFloor(z) }, "Floor " + (z + 1)));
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
  reset.addEventListener("click", async () => {
    const question = { body: "Remove every tick on every floor of this course?", action: "Reset", danger: true, anchor: reset };
    if (await rcj.dialog.confirm(question)) save(Object.keys(ticks), false);
  });
  window.addEventListener("focus", refresh);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  showFloor(0);
  summarize();
};
