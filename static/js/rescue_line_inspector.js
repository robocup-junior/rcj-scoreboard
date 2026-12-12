/*
 * The panel of one tile of a Line map in the docked inspector (rescue_map_inspector.js hands it
 * over through `kit.inspect`): the design with its picture, what the design itself carries (the
 * gap, intersection and seesaw counts of its picture are read only, with the note when the rule set
 * has no input for them), the turn, the start and restart tile, the floor changes and what is
 * placed on it. Every change goes through `core.commit`, so the one undo stack covers it.
 *
 * Browser: window.RCJLineInspector.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const L = root.RCJLineModel;
  const SIDE_WORDS = { north: "N", east: "E", south: "S", west: "W" };

  // A group of buttons, one of `options` ([value, label]) pressed.
  function group(h, label, options, current, pick, focus, disabledFor) {
    const box = h.el("div", { class: "inspector-choice", role: "group", "aria-label": label });
    options.forEach(([value, text]) => {
      const b = h.el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(value === current), "data-focus": focus + "-" + value }, text);
      const why = disabledFor && disabledFor(value);
      if (why) {
        b.disabled = true;
        b.title = why;
      }
      b.addEventListener("click", () => pick(value));
      box.append(b);
    });
    return h.field(label, box);
  }

  function tilePanel(core, host, S, tile, h) {
    const doc = S.doc;
    const found = L.tileAt(doc, tile);
    const design = found ? S.kit.designFor(S, found.design) : null;
    h.heading("Tile " + M.tileName(tile), found ? design.name || found.design : "No tile here");
    if (!found) {
      host.append(h.el("p", { class: "muted" }, "Use the Tile tool to place a design on it."));
      return;
    }
    const preview = h.el("div", { class: "line-preview" });
    preview.append(root.RCJLineView.picture(design, S.env.tileBase, found.rotation));
    host.append(preview);

    Object.keys(design.attrs || {}).forEach((key) => {
      const type = S.types[key];
      host.append(h.readOnly(type ? type.name : key, String(design.attrs[key]), "Part of the tile's picture."));
    });
    if (design.zone) host.append(h.readOnly("Evacuation zone", "Yes"));
    if (design.goal) host.append(h.readOnly("Exit tile", "Yes"));
    const notes = S.env.tileSetMode === "public" ? [] : (S.env.notes || {})[found.design] || [];
    notes.forEach((note) => host.append(h.el("p", { class: "inspector-unlinked", "data-design-note": "" }, note)));
    if (S.env.tilesUrl) {
      const link = h.el("a", { href: S.env.tilesUrl, class: "inspector-note" }, "Edit tiles");
      host.append(h.el("div", { class: "inspector-field" }));
      host.lastChild.append(link);
    }

    const turn = h.el("div", { class: "inspector-choice", role: "group", "aria-label": "Turn" });
    [["Turn left", -1, "turn-left"], ["Turn right", 1, "turn-right"]].forEach(([text, quarters, focus]) => {
      const b = h.el("button", { type: "button", class: "btn inspector-option", "data-focus": focus }, text);
      b.addEventListener("click", () => core.commit("Turn the tile", (d) => L.rotateTile(d, tile, quarters)));
      turn.append(b);
    });
    host.append(h.field("Turned " + found.rotation + "°", turn));

    [["start", "Start tile", "Make this the start tile"], ["start2", "Restart tile", "Make this the restart tile"]].forEach(([which, name, text]) => {
      const mark = doc[which];
      const on = !!mark && mark.x === tile[0] && mark.y === tile[1] && mark.z === tile[2];
      const b = h.el("button", { type: "button", class: "btn btn-sm", "aria-pressed": String(on), "data-focus": which }, on ? "This is the " + name.toLowerCase() : text);
      b.addEventListener("click", () => core.commit(on ? "Clear the " + name.toLowerCase() : "Set the " + name.toLowerCase(), (d) => (on ? L.clearStart(d, which) : L.setStart(d, tile, which))));
      host.append(h.field(name, b));
    });

    [["up", "Leads up a floor", "There is no floor above.", doc.size.floors <= tile[2] + 1], ["down", "Leads down a floor", "There is no floor below.", tile[2] === 0]].forEach(([which, text, why, none]) => {
      const current = found["level_" + which];
      host.append(
        group(
          h,
          text,
          [[ "", "None" ], ...M.SIDES.map((side) => [side, SIDE_WORDS[side]])],
          current || "",
          (side) => core.commit("Change the floor change", (d) => L.setLevel(d, tile, which, side || null)),
          "level-" + which,
          (value) => (value && none ? why : "")
        )
      );
    });

    const here = M.elementsOn(doc, tile);
    host.append(h.el("h4", { class: "map-elements-sub" }, "On this tile"));
    if (!here.length) host.append(h.el("p", { class: "muted" }, "Nothing placed here."));
    const list = h.el("ul", { class: "inspector-counts" });
    here.forEach((e) => {
      const item = h.el("li");
      const open = h.el("button", { type: "button", class: "btn btn-sm", "data-focus": "el-" + e.id }, root.RCJLineView.withCount((S.types[e.type] || { name: e.type + " (not linked)" }).name, root.RCJLineView.countOf(e)));
      open.addEventListener("click", () => core.selectElement(e.id));
      item.append(open);
      list.append(item);
    });
    host.append(list);

    const remove = h.el("button", { type: "button", class: "btn btn-sm btn-danger", "data-focus": "remove-tile" }, "Remove the tile");
    remove.addEventListener("click", () => core.commit("Remove the tile", (d) => L.removeTile(d, tile)));
    const actions = h.el("div", { class: "inspector-actions" });
    actions.append(remove);
    host.append(actions);
  }

  root.RCJLineInspector = { tilePanel };
})(this);
