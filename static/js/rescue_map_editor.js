/**
 * Rescue Line map editor migrated from the CMS editor.
 *
 * Persisted definition shape mirrors the CMS LineMap payload while staying
 * scoreboard-native: tile grid in RescueMap.definition, metadata in columns.
 */
(function () {
  "use strict";

  const TILE_TYPES = window.RCJRescueMapTiles;
  const TILE_TYPE_BY_ID = Object.fromEntries(TILE_TYPES.map((tile) => [tile._id, tile]));
  const LEGACY_TILE_MAP = {
    straight: "570c27c3f5a9dabe23f3af90",
    corner: "570c27c3f5a9dabe23f3af93",
    t_junction: "570c27c3f5a9dabe23f3af9f",
    cross: "570c27c3f5a9dabe23f3afa3",
    dead_end: "58cfd6549792e9313b1610e0",
    checkpoint: "570c27c3f5a9dabe23f3af90",
    start: "570c27c3f5a9dabe23f3af90",
    wall: "570c27c3f5a9dabe23f3af90",
  };
  const LEGACY_TILE_IMAGE = {
    straight: "tile-0.png",
    corner: "tile-3.png",
    t_junction: "tile-15.png",
    cross: "tile-19.png",
    dead_end: "exit.png",
    checkpoint: "tile-0.png",
    start: "tile-0.png",
    wall: "tile-0.png",
  };
  const DIRS = ["top", "right", "bottom", "left"];

  function tileImage(image) {
    if (!image) return "tile-0.png";
    return image.indexOf(".") >= 0 ? image : (LEGACY_TILE_IMAGE[image] || image);
  }

  function intValue(input, fallback) {
    const value = parseInt(input && input.value, 10);
    return Number.isFinite(value) ? value : fallback;
  }

  function boolValue(input) {
    return !!(input && input.checked);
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

  // Line path traversal: a port of rcj-rescue-cms-1 helper/pathFinder.js
  // (findPath), which the CMS runs on every LineMap save, so its output is
  // what CMS maps store. The judge trusts tile.index, so keep this faithful,
  // including the CMS quirks for tiles without a usable path (undefined
  // directions instead of errors).
  const FINISH_TILE_ID = "58cfd6549792e9313b1610e0";

  function rotateDir(dir, rot) {
    switch (rot) {
      case 0:
        return dir;
      case -270:
      case 90:
        if (dir === "top") return "right";
        if (dir === "right") return "bottom";
        if (dir === "bottom") return "left";
        if (dir === "left") return "top";
        return flipDir(dir); // CMS falls through to the 180 case.
      case -180:
      case 180:
        return flipDir(dir);
      case -90:
      case 270:
        if (dir === "top") return "left";
        if (dir === "right") return "top";
        if (dir === "bottom") return "right";
        if (dir === "left") return "bottom";
        return undefined;
      default:
        return undefined;
    }
  }

  function flipDir(dir) {
    if (dir === "top") return "bottom";
    if (dir === "right") return "left";
    if (dir === "bottom") return "top";
    if (dir === "left") return "right";
    return undefined;
  }

  function dir2num(dir) {
    if (dir === "top") return 0;
    if (dir === "right") return 90;
    if (dir === "bottom") return 180;
    if (dir === "left") return 270;
    return undefined;
  }

  function exitDir(tile, entryDir) {
    return rotateDir(tile.tileType.paths[rotateDir(entryDir, -tile.rot)], tile.rot);
  }

  function sideCoord(tile, dir) {
    if (dir === "top") return tile.x + "," + (tile.y - 1);
    if (dir === "right") return (tile.x + 1) + "," + tile.y;
    if (dir === "bottom") return tile.x + "," + (tile.y + 1);
    if (dir === "left") return (tile.x - 1) + "," + tile.y;
    return undefined;
  }

  function nextCoord(tile, entryDir) {
    const exit = exitDir(tile, entryDir);
    const coord = sideCoord(tile, exit);
    if (tile.levelUp !== undefined && exit === tile.levelUp) return coord + "," + (tile.z + 1);
    if (tile.levelDown !== undefined && exit === tile.levelDown) return coord + "," + (tile.z - 1);
    return coord + "," + tile.z;
  }

  function fromCoord(tile, fromDir) {
    return sideCoord(tile, fromDir) + "," + tile.z;
  }

  function isEvacTile(tile) {
    const id = tile && tile.tileType && tile.tileType._id;
    return id === "58cfd6549792e9313b1610e1" || id === "58cfd6549792e9313b1610e2" || id === "58cfd6549792e9313b1610e3";
  }

  function tileAt(tiles, coord) {
    return Object.prototype.hasOwnProperty.call(tiles, coord) ? tiles[coord] : undefined;
  }

  // Recomputes index/next/next_dir/evacEntrance/evacExit of every tile and
  // indexCount/EvacuationAreaLoPIndex of the map. Unlike the CMS this
  // resets evacEntrance/evacExit, indexCount and EvacuationAreaLoPIndex first
  // (the CMS keeps stale values when the start tile is missing or the walk
  // does not reach them) and stops a looping course instead of overflowing
  // the stack.
  function findLinePath(definition) {
    const tiles = definition.tiles;
    Object.keys(tiles).forEach((tileKey) => {
      const [x, y, z] = parseKey(tileKey);
      const tile = tiles[tileKey];
      tile.x = x;
      tile.y = y;
      tile.z = z;
      tile.index = [];
      tile.next = [];
      tile.next_dir = [];
      tile.evacEntrance = -1;
      tile.evacExit = -1;
    });
    definition.indexCount = 0;
    definition.EvacuationAreaLoPIndex = 0;
    const startTile = definition.startTile || {};
    const startTile2 = definition.startTile2 || {};
    const start = tileAt(tiles, key(startTile.x, startTile.y, startTile.z));
    if (!start) return definition;

    // The entry side of the start tile is the (last) path entry whose exit
    // leads to a tile.
    let entryDir = "";
    Object.keys(start.tileType.paths || {}).forEach((dir) => {
      if (tileAt(tiles, nextCoord(start, rotateDir(dir, start.rot))) !== undefined) entryDir = rotateDir(dir, start.rot);
    });

    let current = start;
    let index = 0;
    let chpCount = 0;
    let restarted = false;
    const visited = new Set();
    for (;;) {
      const state = key(current.x, current.y, current.z) + ":" + entryDir + ":" + restarted;
      if (visited.has(state)) break; // The course loops; the CMS would recurse forever.
      visited.add(state);
      if (current.checkPoint) chpCount += 1;
      const nextKey = nextCoord(current, entryDir);
      current.index.push(index);
      definition.indexCount = index + 1;
      const next = tileAt(tiles, nextKey);
      if (current.tileType._id === FINISH_TILE_ID) break;

      current.next_dir.push(exitDir(current, entryDir));
      if (next === undefined || isEvacTile(next)) {
        if (next) next.evacEntrance = dir2num(flipDir(exitDir(current, entryDir)));
        const restart = tileAt(tiles, key(startTile2.x, startTile2.y, startTile2.z));
        definition.EvacuationAreaLoPIndex = chpCount;
        if (!restart || restarted) break;
        current.next.push(key(startTile2.x, startTile2.y, startTile2.z));

        // Continue behind the evacuation area: enter startTile2 from the side
        // that touches an evacuation tile.
        let restartDir = "";
        for (const [dir, target] of Object.entries(restart.tileType.paths || {})) {
          if (dir === "$init" || !target) continue;
          const entry = rotateDir(dir, restart.rot);
          const fromTile = tileAt(tiles, fromCoord(restart, entry));
          if (fromTile !== undefined && isEvacTile(fromTile)) {
            fromTile.evacExit = dir2num(flipDir(entry));
            restartDir = entry;
            break;
          }
        }
        restarted = true;
        current = restart;
        entryDir = restartDir;
      } else {
        current.next.push(nextKey);
        const exit = exitDir(current, entryDir);
        current = next;
        entryDir = flipDir(exit);
      }
      index += 1;
    }
    return definition;
  }

  function tileFromType(tileType, x, y, z, rot) {
    return {
      x,
      y,
      z,
      rot: rot || 0,
      tileType: clone(tileType),
      items: { obstacles: 0, speedbumps: 0, rampPoints: false },
      checkPoint: false,
      index: [],
      next: [],
      next_dir: [],
      evacEntrance: -1,
      evacExit: -1,
    };
  }

  function normalizeTile(raw, coords) {
    const tileType = raw.tileType && raw.tileType._id ? raw.tileType : TILE_TYPE_BY_ID[raw.tileType] || TILE_TYPES[0];
    const tile = tileFromType(tileType, coords[0], coords[1], coords[2], raw.rot || 0);
    tile.items = Object.assign(tile.items, raw.items || {});
    tile.items.obstacles = parseInt(tile.items.obstacles || 0, 10);
    tile.items.speedbumps = parseInt(tile.items.speedbumps || 0, 10);
    tile.items.rampPoints = !!tile.items.rampPoints;
    tile.checkPoint = !!raw.checkPoint;
    tile.levelUp = raw.levelUp || undefined;
    tile.levelDown = raw.levelDown || undefined;
    tile.index = Array.isArray(raw.index) ? raw.index : [];
    tile.next = Array.isArray(raw.next) ? raw.next : [];
    tile.next_dir = Array.isArray(raw.next_dir) ? raw.next_dir : [];
    tile.evacEntrance = Number.isInteger(raw.evacEntrance) ? raw.evacEntrance : -1;
    tile.evacExit = Number.isInteger(raw.evacExit) ? raw.evacExit : -1;
    return tile;
  }

  function normalizeDefinition(definition, form) {
    const width = Math.max(1, parseInt(definition.width || intValue(form.querySelector("[data-map-width]"), 1), 10));
    const length = Math.max(1, parseInt(definition.length || intValue(form.querySelector("[data-map-length]"), 1), 10));
    const height = Math.max(1, parseInt(definition.height || intValue(form.querySelector("[data-map-height]"), 1), 10));
    const normalized = {
      tileSet: definition.tileSet || "5c19d2439590f2d68b15b302",
      name: definition.name || "",
      width,
      length,
      height,
      duration: parseInt(definition.duration || definition.duration_seconds || intValue(form.querySelector("[data-map-duration]"), 480), 10) || 480,
      finished: !!(definition.finished || definition.is_finished),
      startTile: Object.assign({ x: -1, y: -1, z: -1 }, definition.startTile || {}),
      startTile2: Object.assign({ x: -1, y: -1, z: -1 }, definition.startTile2 || {}),
      tiles: {},
      victims: Object.assign({ live: 2, dead: 1 }, definition.victims || {}),
      indexCount: parseInt(definition.indexCount || 0, 10) || 0,
      EvacuationAreaLoPIndex: parseInt(definition.EvacuationAreaLoPIndex || 0, 10) || 0,
      elements: Array.isArray(definition.elements) ? definition.elements : [],
    };

    if (definition.tiles && typeof definition.tiles === "object") {
      Object.keys(definition.tiles).forEach((tileKey) => {
        const coords = parseKey(tileKey);
        if (coords.length !== 3 || coords.some((part) => !Number.isFinite(part))) return;
        normalized.tiles[tileKey] = normalizeTile(definition.tiles[tileKey], coords);
      });
    } else if (definition.cells && typeof definition.cells === "object") {
      Object.keys(definition.cells).forEach((cellKey) => {
        const parts = cellKey.split(",").map((part) => parseInt(part, 10));
        if (parts.length < 2 || parts.some((part) => !Number.isFinite(part))) return;
        const cell = definition.cells[cellKey] || {};
        const tileType = TILE_TYPE_BY_ID[LEGACY_TILE_MAP[cell.tile] || LEGACY_TILE_MAP.straight] || TILE_TYPES[0];
        const z = 0;
        const tile = tileFromType(tileType, parts[0], parts[1], z, cell.rot || 0);
        if (cell.tile === "checkpoint") tile.checkPoint = true;
        if (cell.tile === "start") normalized.startTile = { x: parts[0], y: parts[1], z };
        normalized.tiles[key(parts[0], parts[1], z)] = tile;
      });
    }
    return normalized;
  }

  function readInitialDefinition(root) {
    const script = root.querySelector("#map-definition-data") || root.querySelector("script[type='application/json'][data-map-definition]");
    if (!script) return {};
    try {
      return JSON.parse(script.textContent || "{}");
    } catch (error) {
      return {};
    }
  }

  function init(root) {
    const checking = root.hasAttribute("data-course-check");
    const form = checking ? root : root.querySelector("[data-map-form]");
    const gridEl = root.querySelector("[data-map-grid]");
    const paletteEl = root.querySelector("[data-map-palette]");
    const hiddenInput = root.querySelector("[data-map-definition-input]");
    const floorEl = root.querySelector("[data-map-floors]");
    const selectedCountEl = root.querySelector("[data-map-selected-count]");
    const statusEl = root.querySelector("[data-map-status]");
    const searchInput = root.querySelector("[data-map-tile-search]");
    const baseTileUrl = root.dataset.tileBaseUrl || "/static/images/rescue/line/tiles/";
    const inputs = {
      name: form.querySelector("[name='name']"),
      width: form.querySelector("[data-map-width]"),
      length: form.querySelector("[data-map-length]"),
      height: form.querySelector("[data-map-height]"),
      duration: form.querySelector("[data-map-duration]"),
      finished: form.querySelector("[name='is_finished']"),
      live: form.querySelector("[data-map-live-victims]"),
      dead: form.querySelector("[data-map-dead-victims]"),
    };

    let definition = normalizeDefinition(readInitialDefinition(root), form);
    let tiles = definition.tiles;
    let currentFloor = 0;
    let armedTileType = TILE_TYPES[0];
    let selected = new Set();
    let clipboard = null;
    let pasteMode = false;
    let cutMode = false;
    let lastHover = { x: 0, y: 0 };
    const undoStack = [];
    const redoStack = [];

    function width() { return Math.max(1, intValue(inputs.width, definition.width || 1)); }
    function length() { return Math.max(1, intValue(inputs.length, definition.length || 1)); }
    function height() { return Math.max(1, intValue(inputs.height, definition.height || 1)); }

    function setStatus(message) {
      if (statusEl) statusEl.textContent = message || "";
    }

    function snapshot() {
      return JSON.stringify({ tiles, startTile: definition.startTile, startTile2: definition.startTile2, elements: definition.elements });
    }

    function saveHistory() {
      undoStack.push(snapshot());
      if (undoStack.length > 50) undoStack.shift();
      redoStack.length = 0;
      updateUndoRedoButtons();
    }

    function restoreSnapshot(snapshotText) {
      const data = JSON.parse(snapshotText);
      tiles = data.tiles || {};
      definition.tiles = tiles;
      definition.startTile = data.startTile || { x: -1, y: -1, z: -1 };
      definition.startTile2 = data.startTile2 || { x: -1, y: -1, z: -1 };
      definition.elements = data.elements || [];
      selected.clear();
      updateTileIndex();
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
      updateTileIndex();
      render();
    }

    function updateUndoRedoButtons() {
      const undoBtn = root.querySelector("[data-map-undo]");
      const redoBtn = root.querySelector("[data-map-redo]");
      if (undoBtn) undoBtn.disabled = undoStack.length === 0;
      if (redoBtn) redoBtn.disabled = redoStack.length === 0;
    }

    function serializeDefinition() {
      updateTileIndex();
      definition.name = inputs.name ? inputs.name.value : definition.name;
      definition.width = width();
      definition.length = length();
      definition.height = height();
      definition.duration = intValue(inputs.duration, definition.duration || 480);
      definition.finished = boolValue(inputs.finished);
      definition.victims = {
        live: Math.max(0, intValue(inputs.live, definition.victims.live || 0)),
        dead: Math.max(0, intValue(inputs.dead, definition.victims.dead || 0)),
      };
      definition.tiles = tiles;
      return definition;
    }

    function pruneOutOfBounds() {
      let changed = false;
      Object.keys(tiles).forEach((tileKey) => {
        const [x, y, z] = parseKey(tileKey);
        if (x >= width() || y >= length() || z >= height()) {
          delete tiles[tileKey];
          selected.delete(tileKey);
          changed = true;
        }
      });
      if (definition.startTile.x >= width() || definition.startTile.y >= length() || definition.startTile.z >= height()) definition.startTile = { x: -1, y: -1, z: -1 };
      if (definition.startTile2.x >= width() || definition.startTile2.y >= length() || definition.startTile2.z >= height()) definition.startTile2 = { x: -1, y: -1, z: -1 };
      if (currentFloor >= height()) currentFloor = height() - 1;
      if (changed) saveHistory();
    }

    function updateTileIndex() {
      definition.tiles = tiles;
      findLinePath(definition);
    }

    function tileCount(tileTypeId) {
      return Object.values(tiles).filter((tile) => tile.tileType && tile.tileType._id === tileTypeId).length;
    }

    function renderPalette() {
      const query = (searchInput && searchInput.value ? searchInput.value : "").toLowerCase();
      paletteEl.innerHTML = "";
      TILE_TYPES.filter((tileType) => !query || tileType.image.toLowerCase().includes(query) || tileType._id.includes(query)).forEach((tileType) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "map-editor-tile-btn" + (armedTileType && armedTileType._id === tileType._id ? " active" : "");
        btn.title = tileType.image;
        btn.innerHTML = '<img src="' + baseTileUrl + tileImage(tileType.image) + '" alt=""><span>' + tileType.image.replace(/\.png$/, "") + '</span><small>' + tileCount(tileType._id) + '/100</small>';
        btn.addEventListener("click", () => {
          armedTileType = tileType;
          pasteMode = false;
          renderPalette();
          setStatus("Selected " + tileType.image);
        });
        paletteEl.appendChild(btn);
      });
    }

    function renderFloors() {
      if (!floorEl) return;
      floorEl.innerHTML = "";
      for (let z = 0; z < height(); z += 1) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-sm" + (z === currentFloor ? " btn-primary" : "");
        btn.textContent = "F" + z;
        btn.addEventListener("click", () => {
          currentFloor = z;
          selected.clear();
          render();
        });
        floorEl.appendChild(btn);
      }
    }

    function isStartAt(x, y, z) {
      return definition.startTile.x === x && definition.startTile.y === y && definition.startTile.z === z;
    }

    function isRestartAt(x, y, z) {
      return definition.startTile2.x === x && definition.startTile2.y === y && definition.startTile2.z === z;
    }

    function renderTile(cell, tile, x, y, z) {
      if (!tile) return;
      const img = document.createElement("img");
      img.src = baseTileUrl + tileImage(tile.tileType.image);
      img.alt = tile.tileType.image;
      img.style.transform = "rotate(" + (tile.rot || 0) + "deg)";
      cell.appendChild(img);
      const badges = [];
      if (tile.checkPoint) badges.push(["checkpoint", "✓"]);
      if (isStartAt(x, y, z)) badges.push(["start", "S"]);
      if (isRestartAt(x, y, z)) badges.push(["restart", "R"]);
      if (tile.items && tile.items.obstacles > 0) badges.push(["obstacle", "▣" + tile.items.obstacles]);
      if (tile.items && tile.items.speedbumps > 0) badges.push(["speedbump", "═" + tile.items.speedbumps]);
      if (tile.items && tile.items.rampPoints) badges.push(["ramp", "▲"]);
      if (tile.levelUp) badges.push(["level-up", "↑" + (tile.levelUp[0] || "").toUpperCase()]);
      if (tile.levelDown) badges.push(["level-down", "↓" + (tile.levelDown[0] || "").toUpperCase()]);
      if (tile.index && tile.index.length) badges.push(["index", tile.index.map((i) => i + 1).join(",")]);
      badges.forEach(([kind, label]) => {
        const badge = document.createElement("span");
        badge.className = "map-editor-badge " + kind;
        badge.textContent = label;
        cell.appendChild(badge);
      });
    }

    function renderGrid() {
      gridEl.style.gridTemplateColumns = "repeat(" + width() + ", 60px)";
      gridEl.innerHTML = "";
      for (let y = 0; y < length(); y += 1) {
        for (let x = 0; x < width(); x += 1) {
          const tileKey = key(x, y, currentFloor);
          const tile = tiles[tileKey];
          const cell = document.createElement("button");
          cell.type = "button";
          cell.className = "map-editor-cell" + (tile ? "" : " is-empty") + (selected.has(tileKey) ? " is-selected" : "") + (pasteMode && clipboard && ghostHasTile(x, y) ? " is-ghost" : "");
          cell.dataset.x = x;
          cell.dataset.y = y;
          cell.dataset.z = currentFloor;
          renderTile(cell, tile, x, y, currentFloor);
          gridEl.appendChild(cell);
          if (checking) {
            if (tile) cell.dataset.checkTile = tileKey;
            else cell.disabled = true;
            continue;
          }
          cell.addEventListener("mouseenter", () => { lastHover = { x, y }; if (pasteMode) renderGrid(); });
          cell.addEventListener("contextmenu", (event) => {
            event.preventDefault();
            if (tile) openTileModal(tileKey);
          });
          cell.addEventListener("click", (event) => onCellClick(event, x, y, currentFloor));
        }
      }
      if (selectedCountEl) selectedCountEl.textContent = selected.size;
      if (!checking) root.dispatchEvent(new CustomEvent("map:render"));
    }

    function ghostHasTile(x, y) {
      if (!clipboard) return false;
      return Object.keys(clipboard.tiles).some((clipKey) => {
        const [cx, cy, cz] = parseKey(clipKey);
        return x === lastHover.x + cx && y === lastHover.y + cy && currentFloor + cz < height();
      });
    }

    function onCellClick(event, x, y, z) {
      // The Elements mode takes the click (places or selects); otherwise the tile editing below runs.
      const detail = { x, y, z, event, cell: event.currentTarget };
      if (!root.dispatchEvent(new CustomEvent("map:tile", { cancelable: true, detail }))) return;
      const tileKey = key(x, y, z);
      const existing = tiles[tileKey];
      if (pasteMode) {
        pasteClipboard(x, y, z);
        return;
      }
      if ((event.ctrlKey || event.metaKey) && existing) {
        if (selected.has(tileKey)) selected.delete(tileKey); else selected.add(tileKey);
        renderGrid();
        return;
      }
      saveHistory();
      if (existing && armedTileType && existing.tileType._id === armedTileType._id) {
        existing.rot = ((existing.rot || 0) + 90) % 360;
      } else if (armedTileType) {
        tiles[tileKey] = tileFromType(armedTileType, x, y, z, 0);
      }
      updateTileIndex();
      render();
    }

    function render() {
      updateTileIndex();
      renderFloors();
      renderPalette();
      renderGrid();
      updateUndoRedoButtons();
    }

    function selectedKeys() {
      return Array.from(selected).filter((tileKey) => tiles[tileKey]);
    }

    function copySelection(markCut) {
      const keys = selectedKeys();
      if (!keys.length) return;
      let minX = Infinity;
      let minY = Infinity;
      let minZ = Infinity;
      keys.forEach((tileKey) => {
        const [x, y, z] = parseKey(tileKey);
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        minZ = Math.min(minZ, z);
      });
      clipboard = { tiles: {}, sourceKeys: markCut ? keys : [] };
      keys.forEach((tileKey) => {
        const [x, y, z] = parseKey(tileKey);
        clipboard.tiles[key(x - minX, y - minY, z - minZ)] = clone(tiles[tileKey]);
      });
      pasteMode = true;
      cutMode = !!markCut;
      selected.clear();
      setStatus((markCut ? "Cut" : "Copied") + " " + keys.length + " tile(s). Click a target cell to stamp.");
      renderGrid();
    }

    function pasteClipboard(x, y, z) {
      if (!clipboard) return;
      saveHistory();
      if (cutMode) {
        clipboard.sourceKeys.forEach((tileKey) => delete tiles[tileKey]);
      }
      Object.keys(clipboard.tiles).forEach((clipKey) => {
        const [dx, dy, dz] = parseKey(clipKey);
        const nx = x + dx;
        const ny = y + dy;
        const nz = z + dz;
        if (nx < 0 || nx >= width() || ny < 0 || ny >= length() || nz < 0 || nz >= height()) return;
        const tile = clone(clipboard.tiles[clipKey]);
        tile.x = nx;
        tile.y = ny;
        tile.z = nz;
        tiles[key(nx, ny, nz)] = tile;
      });
      pasteMode = false;
      cutMode = false;
      updateTileIndex();
      render();
    }

    function openTileModal(tileKey) {
      const tile = tiles[tileKey];
      if (!tile) return;
      const [x, y, z] = parseKey(tileKey);
      const overlay = document.createElement("div");
      overlay.className = "map-editor-modal-backdrop";
      overlay.innerHTML = '<div class="map-editor-modal" role="dialog" aria-modal="true">' +
        '<div class="map-editor-modal-head"><strong>Tile properties</strong><button type="button" data-close>&times;</button></div>' +
        '<div class="map-editor-modal-body">' +
        '<label>Speed bumps <input type="number" min="0" data-speedbumps></label>' +
        '<label>Obstacles <input type="number" min="0" data-obstacles></label>' +
        '<label><input type="checkbox" data-ramp> Ramp point</label>' +
        '<label><input type="checkbox" data-checkpoint> Checkpoint</label>' +
        '<label><input type="checkbox" data-start> Course start</label>' +
        '<label><input type="checkbox" data-restart> Restart after evacuation</label>' +
        '<fieldset><legend>Floor transition</legend><div class="map-editor-dir-grid"></div></fieldset>' +
        '</div>' +
        '<div class="map-editor-modal-foot"><button type="button" class="btn" data-cancel>Cancel</button><button type="button" class="btn btn-primary" data-save>Apply</button></div>' +
        '</div>';
      document.body.appendChild(overlay);
      const speed = overlay.querySelector("[data-speedbumps]");
      const obstacles = overlay.querySelector("[data-obstacles]");
      const ramp = overlay.querySelector("[data-ramp]");
      const checkpoint = overlay.querySelector("[data-checkpoint]");
      const start = overlay.querySelector("[data-start]");
      const restart = overlay.querySelector("[data-restart]");
      speed.value = tile.items.speedbumps || 0;
      obstacles.value = tile.items.obstacles || 0;
      ramp.checked = !!tile.items.rampPoints;
      checkpoint.checked = !!tile.checkPoint;
      start.checked = isStartAt(x, y, z);
      restart.checked = isRestartAt(x, y, z);
      let levelUp = tile.levelUp;
      let levelDown = tile.levelDown;
      const dirGrid = overlay.querySelector(".map-editor-dir-grid");
      DIRS.forEach((dir) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.dataset.dir = dir;
        function sync() {
          btn.className = "btn btn-sm" + (levelUp === dir ? " btn-success" : levelDown === dir ? " btn-danger" : "");
          btn.textContent = dir + (levelUp === dir ? " ↑" : levelDown === dir ? " ↓" : "");
        }
        btn.addEventListener("click", () => {
          if (levelUp === dir) {
            levelUp = undefined;
            levelDown = z > 0 ? dir : undefined;
          } else if (levelDown === dir) {
            levelDown = undefined;
          } else if (z < height() - 1) {
            levelUp = dir;
            levelDown = undefined;
          } else if (z > 0) {
            levelDown = dir;
            levelUp = undefined;
          }
          Array.from(dirGrid.children).forEach((child) => child.dispatchEvent(new CustomEvent("sync")));
        });
        btn.addEventListener("sync", sync);
        dirGrid.appendChild(btn);
        sync();
      });
      function close() { overlay.remove(); }
      overlay.querySelector("[data-close]").addEventListener("click", close);
      overlay.querySelector("[data-cancel]").addEventListener("click", close);
      overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
      overlay.querySelector("[data-save]").addEventListener("click", () => {
        saveHistory();
        tile.items.speedbumps = Math.max(0, intValue(speed, 0));
        tile.items.obstacles = Math.max(0, intValue(obstacles, 0));
        tile.items.rampPoints = !!ramp.checked;
        tile.checkPoint = !!checkpoint.checked;
        tile.levelUp = levelUp;
        tile.levelDown = levelDown;
        if (start.checked) definition.startTile = { x, y, z };
        else if (isStartAt(x, y, z)) definition.startTile = { x: -1, y: -1, z: -1 };
        if (restart.checked) definition.startTile2 = { x, y, z };
        else if (isRestartAt(x, y, z)) definition.startTile2 = { x: -1, y: -1, z: -1 };
        updateTileIndex();
        close();
        render();
      });
    }

    function estimateMaxScore() {
      const data = serializeDefinition();
      let score = 5; // show-up/drop tile baseline from CMS line scorer.
      Object.values(data.tiles).forEach((tile) => {
        const passes = Math.max(1, (tile.index || []).length || 1);
        if (tile.checkPoint) score += 10;
        if (tile.tileType.gaps) score += 10 * tile.tileType.gaps * passes;
        if (tile.tileType.intersections) score += 10 * tile.tileType.intersections * passes;
        if (tile.tileType.seesaw) score += 20 * tile.tileType.seesaw * passes;
        if (tile.items.obstacles) score += 20 * tile.items.obstacles * passes;
        if (tile.items.speedbumps) score += 10 * tile.items.speedbumps * passes;
        if (tile.items.rampPoints) score += 10 * passes;
      });
      score += (data.victims.live || 0) * 15 + (data.victims.dead || 0) * 10;
      window.alert("Estimated max score: " + score + " points");
    }

    async function downloadPng() {
      const data = serializeDefinition();
      const cellSize = 64;
      const canvas = document.createElement("canvas");
      canvas.width = data.width * cellSize;
      canvas.height = data.length * cellSize;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.strokeStyle = "#e5e7eb";
      for (let y = 0; y < data.length; y += 1) {
        for (let x = 0; x < data.width; x += 1) {
          ctx.strokeRect(x * cellSize, y * cellSize, cellSize, cellSize);
          const tile = data.tiles[key(x, y, currentFloor)];
          if (!tile) continue;
          const img = new Image();
          img.src = baseTileUrl + tileImage(tile.tileType.image);
          await img.decode().catch(() => null);
          ctx.save();
          ctx.translate(x * cellSize + cellSize / 2, y * cellSize + cellSize / 2);
          ctx.rotate(((tile.rot || 0) * Math.PI) / 180);
          ctx.drawImage(img, -cellSize / 2 + 3, -cellSize / 2 + 3, cellSize - 6, cellSize - 6);
          ctx.restore();
          ctx.fillStyle = "#111827";
          ctx.font = "12px sans-serif";
          if (tile.checkPoint) ctx.fillText("CP", x * cellSize + 4, y * cellSize + 13);
          if (isStartAt(x, y, currentFloor)) ctx.fillText("S", x * cellSize + 4, y * cellSize + 28);
          if (isRestartAt(x, y, currentFloor)) ctx.fillText("R", x * cellSize + 4, y * cellSize + 43);
        }
      }
      const link = document.createElement("a");
      link.download = (data.name || "line-map") + "-F" + currentFloor + ".png";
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

    root.querySelector("[data-map-undo]").addEventListener("click", () => {
      if (!undoStack.length) return;
      redoStack.push(snapshot());
      restoreSnapshot(undoStack.pop());
    });
    root.querySelector("[data-map-redo]").addEventListener("click", () => {
      if (!redoStack.length) return;
      undoStack.push(snapshot());
      restoreSnapshot(redoStack.pop());
    });
    root.querySelector("[data-map-copy]").addEventListener("click", () => copySelection(false));
    root.querySelector("[data-map-cut]").addEventListener("click", () => copySelection(true));
    root.querySelector("[data-map-delete]").addEventListener("click", () => {
      const keys = selectedKeys();
      if (!keys.length) return;
      saveHistory();
      keys.forEach((tileKey) => delete tiles[tileKey]);
      selected.clear();
      updateTileIndex();
      render();
    });
    root.querySelector("[data-map-rotate]").addEventListener("click", () => {
      const keys = selectedKeys();
      if (!keys.length) return;
      saveHistory();
      keys.forEach((tileKey) => { tiles[tileKey].rot = ((tiles[tileKey].rot || 0) + 90) % 360; });
      updateTileIndex();
      render();
    });
    root.querySelector("[data-map-paste]").addEventListener("click", () => {
      if (!clipboard) return;
      pasteMode = !pasteMode;
      setStatus(pasteMode ? "Paste mode active. Click a target cell." : "");
      renderGrid();
    });
    root.querySelector("[data-map-maxscore]").addEventListener("click", estimateMaxScore);
    root.querySelector("[data-map-png]").addEventListener("click", downloadPng);

    [inputs.width, inputs.length, inputs.height].forEach((input) => {
      if (!input) return;
      input.addEventListener("change", () => { pruneOutOfBounds(); render(); });
    });
    if (searchInput) searchInput.addEventListener("input", renderPalette);

    form.addEventListener("submit", () => {
      hiddenInput.value = JSON.stringify(serializeDefinition());
    });

    // What rescue_map_elements.js works with: the live definition, the floor and one undoable edit.
    root.rcjMap = {
      kind: "line",
      definition: () => Object.assign(definition, { width: width(), length: length(), height: height() }),
      floor: () => currentFloor,
      setFloor: (z) => { currentFloor = z; selected.clear(); render(); },
      edit,
      serialize: serializeDefinition,
    };

    document.addEventListener("keydown", (event) => {
      if (!root.isConnected || ["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) return;
      const cmd = event.ctrlKey || event.metaKey;
      if (cmd && event.key.toLowerCase() === "z" && !event.shiftKey) { event.preventDefault(); root.querySelector("[data-map-undo]").click(); }
      else if (cmd && (event.key.toLowerCase() === "y" || (event.key.toLowerCase() === "z" && event.shiftKey))) { event.preventDefault(); root.querySelector("[data-map-redo]").click(); }
      else if (cmd && event.key.toLowerCase() === "c") { event.preventDefault(); copySelection(false); }
      else if (cmd && event.key.toLowerCase() === "x") { event.preventDefault(); copySelection(true); }
      else if (cmd && event.key.toLowerCase() === "v") { event.preventDefault(); if (clipboard) pasteMode = true; renderGrid(); }
      else if (event.key === "Delete" || event.key === "Backspace") { if (selected.size) { event.preventDefault(); root.querySelector("[data-map-delete]").click(); } }
      else if (event.key === "Escape") { pasteMode = false; cutMode = false; selected.clear(); renderGrid(); }
    });

    if (inputs.height) inputs.height.value = definition.height;
    if (inputs.live) inputs.live.value = definition.victims.live;
    if (inputs.dead) inputs.dead.value = definition.victims.dead;
    render();
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-map-editor]").forEach(init);
  });
})();
