/*
 * The Maze builder's tools: Wall (draw and erase edges), Tile (floor, a tile type that robots may
 * not enter, the start tile, a floor change), Element (arm a type from the palette, then a tile or
 * an edge) and Select (a block of tiles: move, copy, paste, rotate, delete); the tool rail, the
 * options row of each tool and the keyboard shortcuts. Every change goes through `core.commit`, so
 * one undo stack covers all of it.
 *
 * `core` (rescue_map_builder.js): { state, commit(label, fn(doc, types), patch), say(text, isError),
 * render(), selectElement(id), selectTile(tile), undo(), redo(), focusTile(tile), showFloor(z),
 * openGuide() }. `refs`: { tools (the buttons, [data-tool]), options (the options row), kit }. `kit`
 * is the Line builder's (rescue_line_tools.js, none for Maze): it takes over what the tools do on a
 * Line map (kit.options(row, s) for the tools that are not the element palette, kit.count(typeId),
 * kit.elementHint, kit.tileClick(tile, info) for the Tile and Element tools, kit.key(ev, k) -> handled,
 * kit.remove(tile) for Delete).
 *
 * Browser: window.RCJMapTools.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const Sel = root.RCJMapSelection;
  const TOOLS = ["wall", "tile", "element", "select"];
  const KEY_TOOL = { w: "wall", t: "tile", e: "element", s: "select" };
  const EDGE_WORDS = { north: "North", east: "East", south: "South", west: "West" };

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function create(core, refs) {
    const S = core.state;
    const kit = refs.kit || null;
    let clip = null;

    // The types the palette offers: placed with the Element tool (not the start tile, not a tile
    // robots may not enter: those are the Tile tool's).
    function palette() {
      return core.typeList().filter((t) => !(t.store && t.store.kind === "start") && !M.flag(t, "no_entry") && (t.store || {}).kind !== "graphics");
    }

    function blockers() {
      return core.typeList().filter((t) => !M.onEdge(t) && M.flag(t, "no_entry"));
    }

    function setTool(name) {
      S().tool = name;
      refs.tools.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tool === name)));
      if (name !== "element") S().armed = null;
      options();
      core.render();
    }

    function arm(typeId) {
      S().armed = S().armed === typeId ? null : typeId;
      S().tool = "element";
      refs.tools.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tool === "element")));
      options();
      const type = core.types()[S().armed];
      core.say(type ? "Armed " + type.name + (M.onEdge(type) ? ". Click a tile near an edge, or choose the edge and press Enter." : ". Click a tile.") : "Nothing armed.");
    }

    function count(typeId) {
      return core.state().doc.elements.filter((e) => e.type === typeId).length;
    }

    // --- the options row -----------------------------------------------------------------------

    function button(label, attrs, onClick) {
      const b = el("button", Object.assign({ type: "button", class: "btn btn-sm" }, attrs), label);
      b.addEventListener("click", onClick);
      return b;
    }

    function options() {
      const s = S();
      const row = refs.options;
      row.replaceChildren();
      row.dataset.optionsFor = s.tool;
      if (kit && s.tool !== "element") {
        kit.options(row, s);
      } else if (s.tool === "wall") {
        row.append(el("p", { class: "muted" }, "Drag along the edges between tiles to draw walls. Shift+drag erases, a click on a wall takes it away. The outer wall stays. Keyboard: Shift+Arrow on a tile."));
      } else if (s.tool === "tile") {
        tileOptions(row, s);
      } else if (s.tool === "element") {
        elementOptions(row, s);
      } else {
        selectOptions(row, s);
      }
    }

    function tileOptions(row, s) {
      const group = el("div", { class: "builder-options-group", role: "group", "aria-label": "Tile" });
      const modes = [["floor", "Floor"], ...blockers().map((t) => [t.id, t.name]), ["start", "Start tile"]];
      if (s.doc.size.floors > 1) modes.push(["stairs", "Floor change"]);
      modes.forEach(([id, label]) => {
        group.append(button(label, { "data-tile-mode": id, "aria-pressed": String(s.tileMode === id) }, () => { s.tileMode = id; options(); }));
      });
      row.append(group);
      if (s.tileMode === "stairs") {
        const pick = el("select", { "aria-label": "Leads to floor", "data-stairs-to": "" });
        for (let f = 0; f < s.doc.size.floors; f += 1) {
          if (f !== s.floor) pick.append(el("option", { value: String(f) }, "Leads to floor " + f));
        }
        if (s.stairsTo === null || s.stairsTo === s.floor) s.stairsTo = Number(pick.value);
        pick.value = String(s.stairsTo);
        pick.addEventListener("change", () => { s.stairsTo = Number(pick.value); });
        row.append(pick);
      }
      row.append(el("p", { class: "muted" }, "Click a tile. Floor takes a tile type off again; clicking a placed tile type or the start tile again clears it."));
    }

    function elementOptions(row, s) {
      const group = el("div", { class: "builder-options-group builder-palette", role: "group", "aria-label": "Element types", "data-elements-palette": "" });
      palette().forEach((t, i) => {
        const chip = el("button", { type: "button", class: "btn btn-sm builder-chip", "aria-pressed": String(s.armed === t.id), "data-type": t.id });
        chip.style.setProperty("--swatch", t.colour || "#64748b");
        chip.append(el("span", { class: "sym" }, t.glyph || t.symbol || t.id), " " + t.name + " ");
        chip.append(el("span", { class: "count" }, String(kit ? kit.count(t.id) : count(t.id))));
        if (i < 9) chip.title = "Key " + (i + 1);
        chip.addEventListener("click", () => arm(t.id));
        group.append(chip);
      });
      row.append(group);
      const armed = core.types()[s.armed];
      if (armed && M.onEdge(armed)) {
        const edges = el("div", { class: "builder-options-group", role: "group", "aria-label": "Edge for the keyboard" });
        edges.append(el("span", { class: "muted" }, "Edge (keyboard)"));
        M.SIDES.forEach((side) => {
          edges.append(button(EDGE_WORDS[side], { "data-edge": side, "aria-pressed": String(s.armedEdge === side) }, () => { s.armedEdge = side; options(); }));
        });
        row.append(edges);
      }
      if (!palette().length) row.append(el("p", { class: "muted" }, "The rules of this stage have no element types to place."));
      else row.append(el("p", { class: "muted" }, kit ? kit.elementHint : "Pick a type, then click a tile (near the edge for a victim). Arrow keys move over the tiles, Enter places, Delete takes it off, Shift+Arrow uses that edge. Keys 1 to 9 pick a type."));
    }

    function selectOptions(row, s) {
      const group = el("div", { class: "builder-options-group", role: "group", "aria-label": "Block" });
      const has = !!s.selection;
      [
        ["Copy", "copy", has, copy],
        ["Cut", "cut", has, cut],
        ["Paste", "paste", !!clip, paste],
        ["Rotate", "rotate", has, rotate],
        ["Delete", "delete", has, clear],
      ].forEach(([label, id, enabled, run]) => {
        const b = button(label, { "data-select-action": id }, run);
        b.disabled = !enabled;
        group.append(b);
      });
      row.append(group, el("p", { class: "muted" }, "Drag over tiles to select a block. Ctrl+C, Ctrl+X, Ctrl+V, R to turn it, Delete, Alt+Arrow to move it."));
    }

    // --- the grid's calls ---------------------------------------------------------------------

    function tileClick(tile, info) {
      const s = S();
      if (kit && s.tool !== "select") return kit.tileClick(tile, info);
      if (s.tool === "element") return elementClick(tile, info);
      if (s.tool === "tile") return tileTool(tile);
      core.select(tile, tile);
    }

    function edgeFor(info) {
      return info.keyboard || !info.side ? S().armedEdge : info.side;
    }

    function elementClick(tile, info) {
      const s = S();
      const type = core.types()[s.armed];
      if (!type) {
        core.selectTile(tile);
        return;
      }
      const edge = M.onEdge(type) ? edgeFor(info) : null;
      const there = M.elementsOn(s.doc, tile).find((e) => e.type === type.id && (e.edge || null) === edge);
      if (there) {
        core.commit("Remove " + type.name, (d, types) => M.remove(d, types, type.id, tile, edge), { selectedElement: null });
        core.say("Removed " + type.name + " at tile " + M.tileName(tile) + ".");
      } else if (core.commit("Place " + type.name, (d, types) => M.place(d, types, type.id, tile, edge), (made) => ({ selectedElement: made.id }))) {
        core.say("Placed " + type.name + (edge ? " on the " + edge + " edge" : "") + " at tile " + M.tileName(tile) + ".");
      }
      core.focusTile(tile);
    }

    function tileTool(tile) {
      const s = S();
      const mode = s.tileMode;
      const here = M.elementsOn(s.doc, tile);
      if (mode === "floor") {
        const walled = here.filter((e) => !e.edge && M.flag(core.types()[e.type], "no_entry"));
        if (!walled.length) return core.say("Already a floor tile.");
        core.commit("Make a floor tile", (d) => { d.elements = d.elements.filter((e) => !walled.some((w) => w.id === e.id)); });
      } else if (mode === "start") {
        if (M.isStart(s.doc, tile)) core.commit("Clear the start tile", (d) => M.clearStart(d));
        else core.commit("Set the start tile", (d, types) => M.setStart(d, types, tile));
      } else if (mode === "stairs") {
        const now = M.stairsOf(s.doc, tile);
        core.commit("Change the floor change", (d) => M.setStairs(d, tile, now === s.stairsTo ? null : s.stairsTo));
      } else {
        const type = core.types()[mode];
        const there = here.find((e) => e.type === mode && !e.edge);
        if (there) core.commit("Make a floor tile", (d, types) => M.remove(d, types, mode, tile, null));
        else core.commit("Place " + type.name, (d, types) => M.place(d, types, mode, tile, null));
      }
      core.focusTile(tile);
    }

    function mark(id, ev) {
      const s = S();
      if (s.tool === "wall" || (s.tool === "element" && s.armed)) return false;
      core.selectElement(id);
      return true;
    }

    function edgeKey(tile, side) {
      const s = S();
      if (s.tool === "wall") {
        const on = !s.model.hasWall(s.doc, tile[0], tile[1], tile[2], side);
        core.commit(on ? "Draw a wall" : "Erase a wall", (d) => s.model.setWall(d, tile, side, on));
      } else if (kit) {
        // Shift+Arrow means nothing to the Line tools but the wall
      } else if (s.tool === "element") {
        elementClick(tile, { keyboard: false, side });
      } else if (s.tool === "select") {
        const [dx, dy] = M.DELTA[side];
        const from = s.selection ? [s.selection.x0, s.selection.y0, s.floor] : tile;
        const to = s.selection ? [s.selection.x1, s.selection.y1, s.floor] : tile;
        const grown = [Math.max(0, Math.min(s.doc.size.width - 1, to[0] + dx)), Math.max(0, Math.min(s.doc.size.length - 1, to[1] + dy)), s.floor];
        core.select(from, grown);
      }
    }

    // --- the block -----------------------------------------------------------------------------

    function rectOf(s) {
      return s.selection;
    }

    function copy() {
      const r = rectOf(S());
      if (!r) return;
      clip = Sel.extract(S().doc, r);
      options();
      core.say("Copied " + clip.w + " × " + clip.h + " tiles.");
    }

    function cut() {
      const r = rectOf(S());
      if (!r) return;
      clip = Sel.extract(S().doc, r);
      core.commit("Cut a block", (d) => Sel.clear(d, r));
      options();
      core.say("Cut " + clip.w + " × " + clip.h + " tiles.");
    }

    function clear() {
      const r = rectOf(S());
      if (!r) return;
      core.commit("Delete a block", (d) => Sel.clear(d, r));
      core.say("Cleared the block. The start tile stays.");
    }

    function paste() {
      const s = S();
      if (!clip) return;
      const at = s.selection ? [s.selection.x0, s.selection.y0] : core.focused() ? [core.focused()[0], core.focused()[1]] : [0, 0];
      const z = s.floor;
      core.commit(
        "Paste a block",
        (d, types) => {
          const dropped = Sel.paste(d, types, clip, at[0], at[1], z);
          if (dropped) core.say(dropped + " placement" + (dropped === 1 ? "" : "s") + " did not fit and were left out.");
        },
        { selection: { x0: at[0], y0: at[1], x1: Math.min(at[0] + clip.w - 1, s.doc.size.width - 1), y1: Math.min(at[1] + clip.h - 1, s.doc.size.length - 1), z } }
      );
    }

    function rotate() {
      const s = S();
      const r = rectOf(s);
      if (!r) return;
      const turned = Sel.rotate(Sel.extract(s.doc, r));
      if (r.x0 + turned.w > s.doc.size.width || r.y0 + turned.h > s.doc.size.length) {
        core.say("The block doesn't fit when turned there.", true);
        return;
      }
      core.commit(
        "Turn a block",
        (d, types) => {
          Sel.clear(d, r);
          Sel.paste(d, types, turned, r.x0, r.y0, r.z);
        },
        { selection: { x0: r.x0, y0: r.y0, x1: r.x0 + turned.w - 1, y1: r.y0 + turned.h - 1, z: r.z } }
      );
    }

    function moveKey(side) {
      const s = S();
      const r = rectOf(s);
      if (!r) return;
      const [dx, dy] = M.DELTA[side];
      const next = { x0: r.x0 + dx, y0: r.y0 + dy, x1: r.x1 + dx, y1: r.y1 + dy, z: r.z };
      if (next.x0 < 0 || next.y0 < 0 || next.x1 >= s.doc.size.width || next.y1 >= s.doc.size.length) {
        core.say("The block is at the edge of the map.", true);
        return;
      }
      const lifted = Sel.extract(s.doc, r);
      core.commit(
        "Move a block",
        (d, types) => {
          Sel.clear(d, r);
          Sel.paste(d, types, lifted, next.x0, next.y0, next.z);
        },
        { selection: next }
      );
    }

    // --- keyboard ------------------------------------------------------------------------------

    function typing(target) {
      return !!target && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
    }

    function key(ev) {
      if (ev.defaultPrevented || typing(ev.target) || ev.target.closest("dialog")) return;
      const cmd = ev.ctrlKey || ev.metaKey;
      const k = ev.key.toLowerCase();
      if (cmd) {
        if (k === "z" && !ev.shiftKey) core.undo();
        else if (k === "y" || (k === "z" && ev.shiftKey)) core.redo();
        else if (kit) return;
        else if (k === "c") copy();
        else if (k === "x") cut();
        else if (k === "v") paste();
        else return;
        ev.preventDefault();
        return;
      }
      if (ev.altKey) return;
      if (KEY_TOOL[k] && !ev.shiftKey) {
        setTool(KEY_TOOL[k]);
      } else if (kit && kit.key(ev, k)) {
        // the Line tools' own keys (the digits pick a design, R turns the tile)
      } else if (/^[1-9]$/.test(ev.key) && palette()[Number(ev.key) - 1]) {
        arm(palette()[Number(ev.key) - 1].id);
      } else if (k === "r" && S().tool === "select") {
        rotate();
      } else if (ev.key === "Delete" || ev.key === "Backspace") {
        remove();
      } else if (ev.key === "Escape") {
        core.clearSelection();
        S().armed = null;
        S().armedDesign = null;
        options();
      } else if (ev.key === "?") {
        core.openGuide();
      } else if (ev.key === "PageUp" || ev.key === "]") {
        core.showFloor(S().floor + 1);
      } else if (ev.key === "PageDown" || ev.key === "[") {
        core.showFloor(S().floor - 1);
      } else {
        return;
      }
      ev.preventDefault();
    }

    // Delete: the selected element; else what the tool works on at the focused tile.
    function remove() {
      const s = S();
      if (s.selectedElement) {
        const element = s.doc.elements.find((e) => e.id === s.selectedElement);
        if (element) core.commit("Remove the element", (d) => { d.elements = d.elements.filter((e) => e.id !== element.id); }, { selectedElement: null });
        return;
      }
      if (kit) return kit.remove(core.focused());
      if (s.tool === "select") return clear();
      const tile = core.focused();
      if (!tile) return;
      if (s.tool === "element") {
        const type = core.types()[s.armed];
        if (type) core.commit("Remove " + type.name, (d, types) => M.remove(d, types, type.id, tile, M.onEdge(type) ? s.armedEdge : null));
      } else if (s.tool === "tile") {
        const saved = s.tileMode;
        s.tileMode = "floor";
        tileTool(tile);
        s.tileMode = saved;
      }
    }

    refs.tools.forEach((b) => b.addEventListener("click", () => setTool(b.dataset.tool)));
    document.addEventListener("keydown", (ev) => {
      if (refs.root.isConnected && !refs.root.inert) key(ev);
    });
    // The rail buttons act on the tool too when pressed with the keyboard: Arrow keys move along the rail.
    refs.tools.forEach((b, i) => {
      b.addEventListener("keydown", (ev) => {
        const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[ev.key];
        if (!step) return;
        ev.preventDefault();
        refs.tools[(i + step + refs.tools.length) % refs.tools.length].focus();
      });
    });

    return {
      TOOLS, setTool, options, arm, palette,
      on: { tile: tileClick, mark, edgeKey, moveKey: kit ? () => {} : moveKey },
    };
  }

  root.RCJMapTools = { create };
})(this);
