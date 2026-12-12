/*
 * The map builder page: wires the map document, the grid, the tools, the inspector, the undo
 * stack, the form and the Checks cards together. The same code serves every page that builds a
 * map: it takes an `environment` ({ league, types (the element types in force), ruleSet (is one
 * attached), locked }) and a document, and knows nothing else about where they come from or where
 * a save goes (here: the page's form). `environment.league` "line" adds the Line builder's parts
 * (rescue_line_*.js: the model and the rules of placing, what a tile shows, the tile tool, the
 * panel of a tile) to the same core; Maze runs without them.
 *
 * Reads two JSON scripts, `#map-document` and `#map-environment`. Needs rescue_map_model.js,
 * rescue_cognitive_rings.js, rescue_map_history.js, rescue_map_selection.js, rescue_map_marks.js,
 * rescue_map_edges.js, rescue_map_inspector.js, rescue_map_tools.js, rescue_map_guide.js and, for
 * Maze, rescue_maze_linear.js + rescue_maze_overlay.js, for Line rescue_line_route.js and
 * rescue_line_model.js, rescue_line_view.js, rescue_line_inspector.js, rescue_line_tools.js.
 *
 * Browser: window.RCJMapBuilder.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const Sel = root.RCJMapSelection;

  function json(id) {
    const node = document.getElementById(id);
    return node ? JSON.parse(node.textContent) : null;
  }

  function init(page) {
    const doc = json("map-document");
    const env = json("map-environment");
    const form = page.querySelector("[data-builder-form]");
    const types = M.typeMap(env.types);
    const history = root.RCJMapHistory.create(200);
    const line = env.league === "line";
    const S = {
      doc, env, types, line, model: line ? root.RCJLineModel : M, kit: null,
      floor: 0, tool: line ? "tile" : "wall", armed: null, armedEdge: "north", tileMode: line ? "design" : "floor", stairsTo: null,
      armedDesign: null, route: null,
      selection: null, selectedElement: null, highlight: new Set(),
      analysis: null, locked: !!env.locked, readonly: false,
    };
    const statusEl = page.querySelector("[data-builder-status]");
    const cardsEl = page.querySelector("[data-elements-cards]");
    const inputs = {
      name: form.querySelector("[name='name']"),
      width: form.querySelector("[data-map-width]"),
      length: form.querySelector("[data-map-length]"),
      height: form.querySelector("[data-map-height]"),
      duration: form.querySelector("[data-map-duration]"),
      finished: form.querySelector("[name='is_finished']"),
      leagueTypes: form.querySelectorAll("[data-map-league-type]"),
      live: form.querySelector("[data-map-live-victims]"),
      dead: form.querySelector("[data-map-dead-victims]"),
      definition: form.querySelector("[data-map-definition-input]"),
    };
    let strokeBefore = null;
    let previewTimer = null;
    let previewSerial = 0;

    const core = {
      state: () => S,
      types: () => S.types,
      typeList: () => env.types,
      focused: () => grid.focused(),
      say(text, isError) {
        statusEl.textContent = text;
        statusEl.classList.toggle("is-danger", !!isError);
      },
      // One undoable change: fn(copy of the document, types) may throw a PlacementError (the map is
      // left as it was and the sentence is shown); `patch` (object, or fn(result)) sets view state.
      commit(label, fn, patch) {
        if (S.locked) return false;
        const before = JSON.stringify(S.doc);
        const copy = M.clone(S.doc);
        let result;
        try {
          result = fn(copy, S.types);
        } catch (error) {
          if (!(error instanceof M.PlacementError)) throw error;
          core.say(error.message, true);
          return false;
        }
        if (JSON.stringify(copy) === before) return false;
        history.record(before);
        S.doc = copy;
        S.highlight = new Set();
        Object.assign(S, typeof patch === "function" ? patch(result) : patch || {});
        changed();
        return true;
      },
      render,
      select(a, b) {
        const next = Sel.rect(a, [b[0], b[1], a[2]]);
        const same = S.selection && JSON.stringify(S.selection) === JSON.stringify(next);
        S.selection = next;
        S.selectedElement = null;
        if (!same) {
          grid.render();
          inspector.render();
          tools.options();
        }
      },
      selectTile(tile) { core.select(tile, tile); grid.focusTile(tile); },
      selectElement(id) {
        const element = S.doc.elements.find((e) => e.id === id);
        S.selectedElement = id;
        S.selection = null;
        render();
        if (element) grid.focusTile(element.tile);
      },
      clearSelection() {
        S.selection = null;
        S.selectedElement = null;
        S.highlight = new Set();
        render();
      },
      focusTile: (tile) => grid.focusTile(tile),
      showFloor(z) {
        if (z < 0 || z >= S.doc.size.floors) return;
        S.floor = z;
        S.selection = null;
        render();
      },
      undo() { travel(history.undo(JSON.stringify(S.doc)), "Undone."); },
      redo() { travel(history.redo(JSON.stringify(S.doc)), "Redone."); },
      openGuide: () => guide.open(),
    };

    function travel(text, message) {
      if (text === null) return core.say("Nothing to " + (message === "Undone." ? "undo" : "redo") + ".");
      S.doc = JSON.parse(text);
      S.selection = null;
      S.highlight = new Set();
      if (S.selectedElement && !S.doc.elements.some((e) => e.id === S.selectedElement)) S.selectedElement = null;
      S.floor = Math.min(S.floor, S.doc.size.floors - 1);
      changed();
      core.say(message);
    }

    function analyse() {
      S.analysis = root.RCJMazeOverlay.analyse(S.doc, S.types);
    }

    function renderFloors() {
      const box = page.querySelector("[data-maze-floors]");
      box.replaceChildren();
      for (let z = S.doc.size.floors - 1; z >= 0; z -= 1) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn btn-sm";
        b.textContent = "F" + z;
        b.setAttribute("aria-pressed", String(z === S.floor));
        b.setAttribute("aria-label", "Floor " + z);
        b.addEventListener("click", () => core.showFloor(z));
        box.append(b);
      }
    }

    function renderStatus() {
      if (line) {
        S.kit.renderRoute(page);
      } else {
        const start = page.querySelector("[data-maze-start-status]");
        start.textContent = S.doc.start ? "" : "No start tile yet. Use the Tile tool, Start tile.";
        start.classList.toggle("is-danger", !S.doc.start);
        const reach = page.querySelector("[data-maze-reachable-status]");
        reach.textContent = S.analysis.enabled ? root.RCJMazeOverlay.summary(S.analysis) : "";
        page.querySelectorAll("[data-legend-overlay]").forEach((n) => { n.hidden = !S.analysis.enabled; });
      }
      page.querySelector("[data-builder-undo]").disabled = !history.canUndo() || S.locked;
      page.querySelector("[data-builder-redo]").disabled = !history.canRedo() || S.locked;
      const pdf = page.querySelector("[data-targets-pdf]");
      if (pdf) pdf.hidden = !S.doc.elements.some((e) => (S.types[e.type] || {}).attributes && S.types[e.type].attributes.some((a) => a.kind === "rings"));
    }

    function render() {
      if (line) S.route = root.LineRoute.route(S.doc);
      else analyse();
      renderFloors();
      renderStatus();
      grid.render();
      if (S.selectedElement && !S.doc.elements.some((e) => e.id === S.selectedElement)) S.selectedElement = null;
      inspector.render();
      tools.options();
    }

    function syncInputs() {
      const { width, length, floors } = S.doc.size;
      inputs.width.value = width;
      inputs.length.value = length;
      inputs.height.value = floors;
      inputs.leagueTypes.forEach((r) => { r.checked = r.value === S.doc.league_type; });
    }

    function changed() {
      syncInputs();
      render();
      schedulePreview();
    }

    // The Checks and judge cards for the map on screen, from the server (nothing is stored).
    function schedulePreview() {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(preview, 350);
    }

    async function preview() {
      if (!cardsEl) return;
      const serial = (previewSerial += 1);
      const data = new FormData();
      data.append("csrfmiddlewaretoken", form.querySelector("[name=csrfmiddlewaretoken]").value);
      data.append("action", "elements_preview");
      data.append("definition_json", JSON.stringify(withFormFields()));
      cardsEl.setAttribute("aria-busy", "true");
      try {
        const response = await fetch(form.getAttribute("action") || location.href, { method: "POST", body: data, credentials: "same-origin" });
        if (serial !== previewSerial) return;
        const text = await response.text();
        if (!response.ok) {
          core.say(text, true);
          return;
        }
        cardsEl.innerHTML = text;
        const summary = cardsEl.querySelector("[data-cards-summary]");
        if (summary) page.querySelector("[data-checks-summary]").textContent = summary.dataset.cardsSummary;
        cardsEl.querySelectorAll("[aria-pressed]").forEach((b) => b.setAttribute("aria-pressed", "false"));
      } catch (error) {
        core.say("The checks could not be refreshed.", true);
      } finally {
        if (serial === previewSerial) cardsEl.removeAttribute("aria-busy");
      }
    }

    // The checks' buttons select and highlight the tiles they name.
    cardsEl.addEventListener("click", (event) => {
      const button = event.target.closest("[data-select-tile], [data-highlight-tiles]");
      if (!button) return;
      const keys = (button.dataset.highlightTiles || button.dataset.selectTile || "").split(" ").filter(Boolean);
      if (!keys.length) return;
      const on = button.getAttribute("aria-pressed") !== "true";
      cardsEl.querySelectorAll("[aria-pressed='true']").forEach((b) => b.setAttribute("aria-pressed", "false"));
      S.highlight = new Set(on ? keys : []);
      if (on) {
        const first = M.parseKey(keys[0]);
        S.floor = first[2];
        S.selection = null;
        S.selectedElement = null;
        button.setAttribute("aria-pressed", "true");
        render();
        grid.focusTile(first);
        core.say(keys.length + " tile" + (keys.length === 1 ? "" : "s") + " highlighted on the map.");
      } else {
        render();
      }
    });

    // --- the form -----------------------------------------------------------------------------

    function withFormFields() {
      const out = M.clone(S.doc);
      out.name = inputs.name.value;
      out.duration = Math.max(0, parseInt(inputs.duration.value, 10) || 0);
      out.finished = !!(inputs.finished && inputs.finished.checked);
      const league = form.querySelector("[data-map-league-type]:checked");
      if (league) out.league_type = league.value === "entry" ? "entry" : "standard";
      if (line) out.victims = { live: Math.max(0, parseInt(inputs.live.value, 10) || 0), dead: Math.max(0, parseInt(inputs.dead.value, 10) || 0) };
      return out;
    }

    form.addEventListener("submit", () => {
      inputs.definition.value = JSON.stringify(withFormFields());
    });

    [inputs.width, inputs.length, inputs.height].forEach((input) => {
      input.addEventListener("change", () => {
        const next = [inputs.width, inputs.length, inputs.height].map((i) => Math.max(1, parseInt(i.value, 10) || 1));
        const changedSize = core.commit("Resize the map", (d) => S.model.resize(d, next[0], next[1], next[2]));
        if (!changedSize) syncInputs();
        S.floor = Math.min(S.floor, S.doc.size.floors - 1);
      });
    });
    inputs.leagueTypes.forEach((radio) => {
      radio.addEventListener("change", () => core.commit("Change the league type", (d) => { d.league_type = radio.value === "entry" ? "entry" : "standard"; }));
    });

    page.querySelector("[data-builder-undo]").addEventListener("click", core.undo);
    page.querySelector("[data-builder-redo]").addEventListener("click", core.redo);
    const png = page.querySelector("[data-builder-png]");
    if (png) png.addEventListener("click", downloadPng);

    // A picture of the floor on screen (walls, tile types, start, victims' letters), for a quick look.
    function downloadPng() {
      if (line) return S.kit.png(inputs.name.value || "line-map");
      const { width, length } = S.doc.size;
      const wall = 8;
      const tile = 40;
      const canvas = document.createElement("canvas");
      canvas.width = width * tile + (width + 1) * wall;
      canvas.height = length * tile + (length + 1) * wall;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      for (let y = 0; y < length; y += 1) {
        for (let x = 0; x < width; x += 1) {
          const px = wall + x * (tile + wall);
          const py = wall + y * (tile + wall);
          const spot = [x, y, S.floor];
          const walled = M.elementsOn(S.doc, spot).map((e) => S.types[e.type]).find((t) => t && !M.onEdge(t) && M.flag(t, "no_entry"));
          ctx.fillStyle = walled ? walled.colour || "#0f172a" : "#f8fafc";
          ctx.fillRect(px, py, tile, tile);
          ctx.strokeStyle = "#94a3b8";
          ctx.strokeRect(px, py, tile, tile);
          ctx.fillStyle = "#111827";
          ctx.font = "9px sans-serif";
          if (M.isStart(S.doc, spot)) ctx.fillText("S", px + 2, py + tile - 4);
          M.elementsOn(S.doc, spot).forEach((e, i) => {
            const t = S.types[e.type];
            ctx.fillText((t && (t.glyph || t.symbol)) || "?", px + 2, py + 10 + 9 * i);
          });
          ctx.fillStyle = "#0f172a";
          M.SIDES.forEach((side) => {
            if (!M.hasWall(S.doc, x, y, S.floor, side)) return;
            if (side === "north") ctx.fillRect(px - wall, py - wall, tile + 2 * wall, wall);
            if (side === "south") ctx.fillRect(px - wall, py + tile, tile + 2 * wall, wall);
            if (side === "west") ctx.fillRect(px - wall, py - wall, wall, tile + 2 * wall);
            if (side === "east") ctx.fillRect(px + tile, py - wall, wall, tile + 2 * wall);
          });
        }
      }
      const link = document.createElement("a");
      link.download = (inputs.name.value || "maze-map") + "-F" + S.floor + ".png";
      link.href = canvas.toDataURL("image/png");
      link.click();
    }

    // --- the parts ----------------------------------------------------------------------------

    const grid = root.RCJMapGrid.create(page.querySelector("[data-maze-grid]"), {
      state: () => S,
      on: {
        tile: (tile, info) => tools.on.tile(tile, info),
        mark: (id, event) => tools.on.mark(id, event),
        edgeKey: (tile, side) => tools.on.edgeKey(tile, side),
        moveKey: (side) => tools.on.moveKey(side),
        say: (text, isError) => core.say(text, isError),
        select: (a, b) => core.select(a, b),
        strokeStart() { strokeBefore = JSON.stringify(S.doc); },
        wall(tile, side, on) {
          if (S.locked) return false;
          try {
            return S.model.setWall(S.doc, tile, side, on);
          } catch (error) {
            if (!(error instanceof M.PlacementError)) throw error;
            core.say(error.message, true);
            return false;
          }
        },
        strokeEnd() {
          if (strokeBefore !== null && JSON.stringify(S.doc) !== strokeBefore) {
            history.record(strokeBefore);
            S.highlight = new Set();
            changed();
          }
          strokeBefore = null;
        },
      },
    });
    const inspector = root.RCJMapInspector.create(page.querySelector("[data-builder-inspector]"), core);
    const tools = root.RCJMapTools.create(core, {
      root: page,
      tools: Array.from(page.querySelectorAll("[data-tool]")),
      options: page.querySelector("[data-tool-options]"),
      kit: line ? root.RCJLineTools.create(core) : null,
    });
    const guide = root.RCJMapGuide.create(page);

    if (line) S.kit = root.RCJLineView.create(core);
    syncInputs();
    render();
    tools.setTool(S.tool);
    page.RCJMapBuilder = { core, state: S };
  }

  // The read-only grid of the course check page: one floor at a time, every tile a button the
  // check's marks sit on (a Line map: the placed tiles only).
  function initCheck(page) {
    const doc = json("map-document");
    const env = json("map-environment");
    const line = env.league === "line";
    const S = {
      doc, env, types: M.typeMap(env.types), line, model: line ? root.RCJLineModel : M, kit: null,
      floor: 0, tool: "wall", highlight: new Set(),
      selection: null, selectedElement: null, analysis: null, route: null, locked: true, readonly: true,
    };
    if (line) S.kit = root.RCJLineView.create({ state: () => S });
    const grid = root.RCJMapGrid.create(page.querySelector("[data-maze-grid]"), { state: () => S, on: {} });
    const sized = { width: doc.size.width, length: doc.size.length, height: doc.size.floors };
    root.rcjCourseCheck(page, line ? { ...sized, tiles: doc.tiles } : sized, (floor) => {
      S.floor = floor;
      grid.render();
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-map-builder]").forEach(init);
    document.querySelectorAll("[data-map-check]").forEach(initCheck);
  });

  root.RCJMapBuilder = { init };
})(this);
