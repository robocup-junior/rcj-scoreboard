/** A checklist for one saved course. The editor supplies its read-only grid, one floor at a time. */
window.rcjCourseCheck = function (root, map, renderFloor) {
  "use strict";

  const count = root.querySelector("[data-check-count]");
  const progress = root.querySelector("progress");
  const reset = root.querySelector("[data-check-reset]");
  const floors = root.querySelector("[data-check-floors]");
  const flags = root.querySelector("[data-check-flags]");
  const modes = root.querySelectorAll("[data-action]");
  const storageKey = "course-check:" + root.dataset.courseCheck;
  // Maze has a tile in every square, including squares without special features.
  const total = map.tiles ? Object.values(map.tiles).filter(({ x, y, z }) =>
    x >= 0 && x < map.width && y >= 0 && y < map.length && z >= 0 && z < map.height
  ).length : map.width * map.length * map.height;
  if (!total) {
    count.textContent = "This map has no tiles to check.";
    return;
  }
  root.querySelector("[data-check-controls]").hidden = false;
  progress.max = total;

  let marks = new Map();
  function storageUnavailable() {
    root.querySelector("[data-check-scope]").textContent = "Storage unavailable. Marks disappear when you leave this page.";
  }
  try {
    marks = new Map(JSON.parse(sessionStorage.getItem(storageKey)));
  } catch {
    storageUnavailable();
  }

  function tileLabel(key) {
    const [x, y, z] = key.split(",").map(Number);
    return "F" + z + " · Row " + (y + 1) + ", column " + (x + 1);
  }

  function paint(tile) {
    const key = tile.dataset.checkTile;
    tile.dataset.mark = marks.get(key) || "unchecked";
    tile.title = tileLabel(key) + ", " + tile.dataset.mark;
    tile.setAttribute("aria-label", tile.title);
  }

  function showFloor(z) {
    renderFloor(z);
    root.querySelectorAll("[data-check-tile]").forEach(paint);
    Array.from(floors.children).forEach((button, index) => {
      button.setAttribute("aria-pressed", index === z);
    });
  }

  function selectMode(mode) {
    modes.forEach(button => button.setAttribute("aria-pressed", button.dataset.action === mode));
  }

  function summarize() {
    const flagged = Array.from(marks.keys()).filter(key => marks.get(key) === "flagged");
    const verified = marks.size - flagged.length;
    progress.value = verified;
    count.textContent = verified === total ? "All " + total + " tiles verified" :
      verified + " of " + total + " verified · " + flagged.length + " flagged · " + (total - marks.size) + " unchecked";
    reset.disabled = !marks.size;
    flags.replaceChildren();
    if (flagged.length) flags.append("Flagged tiles");
    flagged.forEach(key => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm";
      button.textContent = tileLabel(key);
      button.addEventListener("click", () => {
        showFloor(Number(key.split(",")[2]));
        selectMode("verified");
        root.querySelector('[data-check-tile="' + key + '"]').focus();
      });
      flags.append(button);
    });
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(Array.from(marks)));
    } catch {
      storageUnavailable();
    }
  }

  if (map.height > 1) {
    for (let z = 0; z < map.height; z++) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm";
      button.textContent = "Floor " + z;
      button.addEventListener("click", () => showFloor(z));
      floors.append(button);
    }
  }
  modes.forEach(button => button.addEventListener("click", () => selectMode(button.dataset.action)));
  root.addEventListener("click", event => {
    const tile = event.target.closest("[data-check-tile]");
    if (!tile) return;
    const key = tile.dataset.checkTile;
    const mode = root.querySelector('[data-action][aria-pressed="true"]').dataset.action;
    if (marks.get(key) === mode) marks.delete(key);
    else marks.set(key, mode);
    paint(tile);
    summarize();
  });
  reset.addEventListener("click", () => {
    window.rcjConfirm("Clear all marks on every floor of this course?", () => {
      marks.clear();
      selectMode("verified");
      root.querySelectorAll("[data-check-tile]").forEach(paint);
      summarize();
    }, "Reset", { danger: true, anchor: reset });
  });
  showFloor(0);
  summarize();
};
