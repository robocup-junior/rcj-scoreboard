/*
 * The Line builder's tools, plugged into the shared tool rail (rescue_map_tools.js, `refs.kit`):
 *  - Tile: arm a design of the tile set (the options row is its palette, with the tile set choice),
 *    then click a tile: an empty one gets the design, the same design turns it a quarter, another
 *    design replaces it (keeping its turn, floor changes and elements). Modes: Place design, Start
 *    tile, Restart tile, Remove. R turns the focused tile, Delete takes it off, the keys 1 to 9 pick
 *    a design.
 *  - Element: the palette of the shared rail; a click adds one (a counted type counts up), Shift+click
 *    or Delete takes one off.
 *  - Wall: the zone's walls (the shared grid draws them; the model refuses any other edge).
 *  - Select: a click selects one tile for the inspector.
 * Every change goes through `core.commit`, so one undo stack covers all of it.
 *
 * Browser: window.RCJLineTools.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const L = root.RCJLineModel;
  const Sel = root.RCJMapSelection;
  const View = root.RCJLineView;
  const MODES = [["design", "Place design"], ["start", "Start tile"], ["start2", "Restart tile"], ["remove", "Remove"]];

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function create(core) {
    const S = core.state;

    // The tile set the map uses: its own choice (in the file), else the one the page opened with.
    function chosen(s) {
      return ["all", "tagged"].includes(s.doc.tile_set.id) ? s.doc.tile_set.id : s.env.tileSet;
    }

    // The designs the palette offers: the chosen set, and those the map already uses.
    function offered(s) {
      const used = new Set(Object.keys(s.doc.tile_set.designs));
      return s.env.designs.filter((d) => chosen(s) === "all" || d.tagged || used.has(d.id));
    }

    function byId(s) {
      const out = {};
      s.env.designs.forEach((d) => { out[d.id] = d; });
      return out;
    }

    function options(row, s) {
      if (s.tool === "wall") {
        row.append(el("p", { class: "muted" }, "Drag along the edges of the evacuation zone to draw its walls. Shift+drag erases, a click on a wall takes it away. A wall goes only on an edge that touches a zone tile. Keyboard: Shift+Arrow on a tile."));
      } else if (s.tool === "select") {
        row.append(el("p", { class: "muted" }, "Click a tile to see it in the inspector: its design, turn, start marks and floor changes."));
      } else {
        tileOptions(row, s);
      }
    }

    function tileOptions(row, s) {
      const modes = el("div", { class: "builder-options-group", role: "group", "aria-label": "Tile" });
      MODES.forEach(([id, label]) => {
        const b = el("button", { type: "button", class: "btn btn-sm", "data-tile-mode": id, "aria-pressed": String(s.tileMode === id) }, label);
        b.addEventListener("click", () => { s.tileMode = id; core.render(); });
        modes.append(b);
      });
      row.append(modes);
      if (s.tileMode !== "design") {
        row.append(el("p", { class: "muted" }, s.tileMode === "remove" ? "Click a tile to take it off the map, with what is placed on it." : "Click a placed tile to make it the " + (s.tileMode === "start" ? "start" : "restart") + " tile; click it again to clear it."));
        return;
      }
      const choices = s.env.tileSetChoices || [];
      const sets = el("div", { class: "builder-options-group", role: "group", "aria-label": "Tile set", "data-tile-set": chosen(s) });
      sets.append(el("span", { class: "muted" }, "Tile set"));
      choices.forEach((c) => {
        const b = el("button", { type: "button", class: "btn btn-sm", "data-value": c.id, "aria-pressed": String(chosen(s) === c.id) }, c.label);
        if (choices.length < 2) b.disabled = true;
        b.addEventListener("click", () => core.commit("Choose the tile set", (d) => { d.tile_set.id = c.id; }));
        sets.append(b);
      });
      row.append(sets);
      const designs = offered(s);
      if (s.armedDesign && !designs.some((d) => d.id === s.armedDesign)) s.armedDesign = null;
      const palette = el("div", { class: "builder-options-group builder-palette", role: "group", "aria-label": "Tile designs", "data-design-palette": "" });
      designs.forEach((d, i) => {
        const chip = el("button", { type: "button", class: "btn btn-sm builder-chip line-chip", "aria-pressed": String(s.armedDesign === d.id), "data-design": d.id });
        chip.append(View.picture(d, s.env.tileBase, 0), el("span", {}, d.name));
        if (i < 9) chip.title = d.name + " (key " + (i + 1) + ")";
        chip.addEventListener("click", () => arm(d.id));
        palette.append(chip);
      });
      row.append(palette);
      row.append(el("p", { class: "muted" }, designs.length
        ? "Pick a design, then click a tile: an empty tile gets it, the same design turns it a quarter, another replaces it. R turns the focused tile, Delete takes it off. Keys 1 to 9 pick a design. With no design picked a click inspects the tile."
        : "The tile set has no designs to place."));
    }

    function arm(id) {
      const s = S();
      s.armedDesign = s.armedDesign === id ? null : id;
      s.tool = "tile";
      s.tileMode = "design";
      core.render();
      const design = byId(s)[s.armedDesign];
      core.say(design ? "Armed " + design.name + ". Click a tile." : "Nothing armed.");
    }

    // --- clicks -------------------------------------------------------------------------------

    function is(mark, tile) {
      return !!mark && mark.x === tile[0] && mark.y === tile[1] && mark.z === tile[2];
    }

    function patchFor(tile) {
      return { selection: Sel.rect(tile, tile), selectedElement: null };
    }

    function tileClick(tile, info) {
      if (S().tool === "element") return elementClick(tile, info);
      tileTool(tile);
    }

    function tileTool(tile) {
      const s = S();
      const found = L.tileAt(s.doc, tile);
      const name = M.tileName(tile);
      if (s.tileMode === "design") {
        if (!s.armedDesign) return core.selectTile(tile);
        const design = byId(s)[s.armedDesign];
        if (found && found.design === s.armedDesign) {
          if (core.commit("Turn the tile", (d) => L.rotateTile(d, tile), patchFor(tile))) core.say("Turned the tile at " + name + ".");
        } else if (core.commit("Place " + design.name, (d) => L.placeTile(d, byId(s), design.id, tile), patchFor(tile))) {
          core.say("Placed " + design.name + " at " + name + ".");
        }
      } else if (s.tileMode === "remove") {
        if (core.commit("Remove the tile", (d) => L.removeTile(d, tile), { selection: null, selectedElement: null })) core.say("Removed the tile at " + name + ".");
      } else {
        const which = s.tileMode;
        const label = which === "start" ? "start" : "restart";
        const on = is(s.doc[which], tile);
        if (core.commit(on ? "Clear the " + label + " tile" : "Set the " + label + " tile", (d) => (on ? L.clearStart(d, which) : L.setStart(d, tile, which)), patchFor(tile))) {
          core.say(on ? "Cleared the " + label + " tile." : "The " + label + " tile is now " + name + ".");
        }
      }
      core.focusTile(tile);
    }

    function elementClick(tile, info) {
      const s = S();
      const type = core.types()[s.armed];
      if (!type) return core.selectTile(tile);
      const here = M.elementsOn(s.doc, tile).some((e) => e.type === type.id);
      const counted = !!L.countAttribute(type);
      if (here && (info.shift || !counted)) {
        if (core.commit("Remove " + type.name, (d, types) => L.removeElement(d, types, type.id, tile), patchFor(tile))) core.say("Removed " + type.name + " at " + M.tileName(tile) + ".");
      } else if (core.commit("Place " + type.name, (d, types) => L.placeElement(d, types, type.id, tile), patchFor(tile))) {
        core.say("Placed " + type.name + " at " + M.tileName(tile) + ".");
      }
      core.focusTile(tile);
    }

    // --- keys ---------------------------------------------------------------------------------

    function key(ev, k) {
      const s = S();
      if (s.tool !== "tile" && s.tool !== "select") return false;
      if (k === "r") {
        const tile = core.focused();
        if (tile) core.commit("Turn the tile", (d) => L.rotateTile(d, tile, ev.shiftKey ? -1 : 1), patchFor(tile));
        return true;
      }
      if (s.tool === "tile" && /^[1-9]$/.test(ev.key) && offered(s)[Number(ev.key) - 1]) {
        arm(offered(s)[Number(ev.key) - 1].id);
        return true;
      }
      return false;
    }

    // Delete: one placement of the armed type with the Element tool, else the tile.
    function remove(tile) {
      const s = S();
      if (!tile) return;
      if (s.tool === "element") {
        const type = core.types()[s.armed];
        if (type) core.commit("Remove " + type.name, (d, types) => L.removeElement(d, types, type.id, tile), patchFor(tile));
      } else if (s.tool !== "wall") {
        core.commit("Remove the tile", (d) => L.removeTile(d, tile), { selection: null, selectedElement: null });
      }
    }

    function count(typeId) {
      return S().doc.elements.filter((e) => e.type === typeId).reduce((sum, e) => sum + View.countOf(e), 0);
    }

    return {
      options, tileClick, key, remove, count,
      elementHint: "Pick a type, then click a tile: a counted type goes up by one each click, Shift+click takes one off. Arrow keys move over the tiles, Enter places, Delete takes one off. Keys 1 to 9 pick a type.",
    };
  }

  root.RCJLineTools = { create };
})(this);
