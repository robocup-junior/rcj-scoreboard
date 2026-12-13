/*
 * The docked inspector: what is selected, drawn from the type's fields. A selected element shows its
 * type, where it sits (with the turn buttons for a wall or corner), the linked rule set input's
 * map-side fields (they appear on their own; a field the link fixes is hidden; `tile` is computed and
 * read only) and the type's own hand fields (text, number, yes/no, choice; a cognitive target's rings
 * with the generator). Effects come from the type, never from a name. A selected tile shows what is
 * on it, why it is linear or floating (Maze) and its design (Line); a block shows what it holds; no
 * selection shows the map: size, shape, and the tool's hint.
 *
 * Browser: window.RCJEditor.inspector.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;
  const L = E.line;
  const Sel = E.selection;
  const FACE_WORDS = { harmed: "Sad: harmed", stable: "Neutral: stable", unharmed: "Happy: unharmed" };

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else if (attrs[k] === true) node.setAttribute(k, "");
      else if (attrs[k] !== false && attrs[k] !== null && attrs[k] !== undefined) node.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function words(s) {
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
  }

  function faceNode(state) {
    const svg = E.draw.svg("svg", { viewBox: "-15 -15 30 30", class: "med-face-icon", "aria-hidden": "true" });
    svg.appendChild(E.draw.face(state, 14));
    return svg;
  }

  // The fields the inspector draws for an element of `type`: the type's own hand fields, and the
  // linked input's map-side fields that the type does not fix and does not define itself.
  function fieldsOf(ed, type) {
    const own = type.fields.slice();
    const have = new Set(own.map((f) => f.key));
    const out = own.map((f) => ({ field: f, source: "hand" }));
    const link = type.link;
    const input = link && ed.env.inputs && ed.env.inputs[link.input];
    if (input) {
      const decided = new Set(own.filter((f) => f.kind === "rings" && f.decides).map((f) => f.decides));
      input.fields.forEach((f) => {
        if (have.has(f.key) || (link.values && f.key in link.values) || decided.has(f.key)) return;
        if (f.source === "map") out.push({ field: f, source: "input" });
        else if (f.source === "computed") out.push({ field: f, source: "computed" });
      });
    }
    return out;
  }

  function optionList(f, entry) {
    let options = (f.options || []).map((o) => (typeof o === "string" ? { key: o, label: words(o) } : o));
    // The state of a victim (a type linked to a list that has one) is harmed, stable or unharmed,
    // whatever the rules list: they decide what an unharmed victim scores (usually no kits).
    if (f.key === "state" && entry.source === "input" && !options.some((o) => o.key === "unharmed")) {
      options = options.concat([{ key: "unharmed", label: "Unharmed" }]);
    }
    return options;
  }

  function mount(ed, host) {
    const rings = root.RCJRings;

    function set(element, key, value, label) {
      ed.edit(label || "change " + key, (d) => {
        const e = d.elements.find((x) => x.id === element.id);
        if (value === undefined) delete e.attrs[key];
        else e.attrs[key] = value;
      });
    }

    function row(label, node, note) {
      const wrap = el("div", { class: "inspector-field" });
      wrap.appendChild(el("p", { class: "inspector-label" }, label));
      wrap.appendChild(node);
      if (note) wrap.appendChild(el("p", { class: "inspector-note muted" }, note));
      return wrap;
    }

    function buttons(items, current, onPick, disabled) {
      const group = el("div", { class: "inspector-choice", role: "group" });
      items.forEach((it) => {
        const b = el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(current === it.key), "data-value": it.key, disabled });
        if (it.face) b.appendChild(faceNode(it.key));
        b.appendChild(document.createTextNode(it.label));
        b.addEventListener("click", () => onPick(it.key));
        group.appendChild(b);
      });
      return group;
    }

    // --- one field -----------------------------------------------------------------------------

    function fieldControl(element, type, entry) {
      const f = entry.field;
      const value = element.attrs[f.key];
      const locked = ed.locked;
      if (entry.source === "computed") {
        const a = ed.derived("maze", (d) => root.RCJMazeOverlay.analyse(d));
        const k = element.tile.join(",");
        const text = !a.hasStart ? "worked out once there is a start tile" : a.linear.has(k) ? "Linear" : "Floating";
        return row(f.label, el("p", { class: "inspector-value", "data-computed": f.key }, text), "Worked out from the walls; you can't set it.");
      }
      if (f.kind === "rings") return ringsControl(element, type, f);
      if (f.kind === "choice") {
        const smiley = f.key === "state" && E.draw.isSmiley(type);
        const items = optionList(f, entry).map((o) => ({ key: o.key, label: smiley ? FACE_WORDS[o.key] || o.label : o.label, face: smiley }));
        const current = value === undefined ? items[0] && items[0].key : value;
        return row(f.label, buttons(items, current, (k) => set(element, f.key, k), locked));
      }
      if (f.kind === "tick") {
        const b = el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(!!value), disabled: locked }, value ? "Yes" : "No");
        b.addEventListener("click", () => set(element, f.key, !value));
        return row(f.label, b);
      }
      if (f.kind === "number") {
        const input = el("input", { type: "number", class: "form-control", value: value === undefined ? "" : value, min: f.min, max: f.max, "aria-label": f.label, disabled: locked });
        input.addEventListener("change", () => {
          const n = Number(input.value);
          if (input.value === "" || Number.isNaN(n)) return;
          set(element, f.key, Math.max(f.min === undefined ? -Infinity : f.min, Math.min(f.max === undefined ? Infinity : f.max, n)));
        });
        return row(f.label, input);
      }
      if (f.kind === "text") {
        const input = el("input", { type: "text", class: "form-control", value: value || "", maxlength: "200", "aria-label": f.label, disabled: locked });
        input.addEventListener("change", () => set(element, f.key, input.value));
        return row(f.label, input, f.show_on_map ? "Shown on the map." : "");
      }
      return row(f.label, el("p", { class: "inspector-value" }, value === undefined ? "—" : String(value)), "This site does not know this kind of field; it is kept as it is.");
    }

    // The five rings, the state they make, the generator and the Fake mark.
    function ringsControl(element, type, f) {
      const rule = f.rings;
      const decides = f.decides || "state";
      const holder = el("div");
      const pattern = Array.isArray(element.attrs[f.key]) ? element.attrs[f.key] : rings.blank(rule);
      const writeRings = (next, mark) => {
        ed.edit("rings", (d) => {
          const e = d.elements.find((x) => x.id === element.id);
          e.attrs[f.key] = next;
          const read = rings.state(next, rule);
          // The state is always the rings'; only a deliberate Fake mark outlives a change.
          if (mark !== undefined) {
            if (mark) e.attrs[decides] = rule.other;
            else delete e.attrs[decides];
          } else if (read !== rule.other) {
            delete e.attrs[decides];
          }
        });
      };
      const control = rings.mount(holder, {
        rings: pattern, rule, disabled: ed.locked,
        onChange: (next) => writeRings(next),
        onDraw: (wanted, next) => writeRings(next, wanted === rule.other),
      });
      void control;
      const read = rings.state(pattern, rule);
      const wrap = row(f.label, holder);
      if (read === rule.other && rule.other) {
        const marked = element.attrs[decides] === rule.other;
        const b = el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(marked), "data-mark-fake": "", disabled: ed.locked }, "Marked " + words(rule.other) + " on purpose");
        b.addEventListener("click", () => ed.edit("mark", (d) => {
          const e = d.elements.find((x) => x.id === element.id);
          if (marked) delete e.attrs[decides];
          else e.attrs[decides] = rule.other;
        }));
        wrap.appendChild(b);
        wrap.appendChild(el("p", { class: "inspector-note muted" }, marked ? "This target is meant to be no victim." : "These rings make no victim state: mark it " + rule.other + " on purpose, or change them."));
      }
      return wrap;
    }

    // --- an element ----------------------------------------------------------------------------

    function elementPanel(element) {
      const type = ed.type(element.type);
      const box = el("div", { class: "inspector-body", "data-panel": "element" });
      if (!type) {
        box.appendChild(el("p", { class: "inspector-unlinked" }, "This element's type is not on the map any more."));
        return box;
      }
      const head = el("h3", { class: "inspector-title" }, type.name);
      box.appendChild(head);
      const [x, y, z] = element.tile;
      box.appendChild(el("p", { class: "inspector-sub muted" }, "Tile " + (x + 1) + ", " + (y + 1) + (ed.doc.size.floors > 1 ? ", floor " + (z + 1) : "") + (type.group ? " · " + type.group : "")));
      if (!type.link && type.id !== D.FLOOR_CHANGE) box.appendChild(el("p", { class: "inspector-note muted" }, "Map only: it scores nothing."));
      else if (type.link && ed.env.ruleSet && !(ed.env.inputs && ed.env.inputs[type.link.input])) {
        box.appendChild(el("p", { class: "inspector-unlinked" }, "Not linked: the rules of this stage have no input for it, so it scores nothing here."));
      }
      const k = D.whereKey(type);
      if (k) {
        const list = k === "wall" ? D.SIDES : D.CORNERS;
        const free = (w) => w === element[k] || !D.elementsOn(ed.doc, element.tile).some((e) => e[k] === w);
        const items = list.map((w) => ({ key: w, label: k === "wall" ? words(w) + " wall" : w.toUpperCase() }));
        const group = buttons(items, element[k], (w) => ed.edit("turn", (d) => P.setDirection(d, element.id, w)), ed.locked);
        group.querySelectorAll("button").forEach((b) => { if (!free(b.dataset.value)) b.setAttribute("aria-disabled", "true"); });
        box.appendChild(row(k === "wall" ? "On the wall" : "In the corner", group, "Turn it with R, or drag the dial round the tile."));
      }
      if (type.id === D.FLOOR_CHANGE) box.appendChild(floorChangeControl(element));
      fieldsOf(ed, type).filter((e) => !(type.id === D.FLOOR_CHANGE && e.field.key === "to")).forEach((entry) => box.appendChild(fieldControl(element, type, entry)));
      const actions = el("div", { class: "inspector-actions d-flex gap-2" });
      const del = el("button", { type: "button", class: "btn btn-sm", "data-delete": "", disabled: ed.locked }, "Delete");
      del.addEventListener("click", () => ed.keys.remove());
      actions.appendChild(del);
      box.appendChild(actions);
      return box;
    }

    // The floor change's own panel: the target floor as buttons, and the partner it makes.
    function floorChangeControl(element) {
      const items = [];
      for (let f = 0; f < ed.doc.size.floors; f += 1) if (f !== element.tile[2]) items.push({ key: String(f), label: "Floor " + (f + 1) });
      const wrap = row("Leads to", buttons(items, String(element.attrs.to), (k) => set(element, "to", Number(k), "change the target floor"), ed.locked),
        "The same tile on the other floor is linked to it automatically: it is shown there, never stored twice.");
      return wrap;
    }

    // --- a tile --------------------------------------------------------------------------------

    function elementList(tile) {
      const here = D.elementsOn(ed.doc, tile);
      if (!here.length) return null;
      const ul = el("ul", { class: "inspector-counts" });
      here.forEach((e) => {
        const t = ed.type(e.type);
        const li = el("li");
        const b = el("button", { type: "button", class: "btn btn-sm" }, (t ? t.name : e.type) + (D.whereOf(e) ? " (" + D.whereOf(e) + ")" : ""));
        b.addEventListener("click", () => ed.select({ kind: "element", id: e.id }));
        li.appendChild(b);
        ul.appendChild(li);
      });
      return ul;
    }

    function startButtons(tile, box) {
      const group = el("div", { class: "inspector-actions d-flex flex-wrap gap-2" });
      const isStart = ed.doc.start && ed.doc.start.x === tile[0] && ed.doc.start.y === tile[1] && ed.doc.start.z === tile[2];
      const b = el("button", { type: "button", class: "btn btn-sm", "aria-pressed": String(!!isStart), disabled: ed.locked, "data-set-start": "" }, isStart ? "This is the start tile" : "Make this the start tile");
      b.addEventListener("click", () => ed.edit("start", (d) => (d.league === "line" ? L.setStart(d, tile) : P.setStart(d, tile))));
      group.appendChild(b);
      if (ed.doc.league === "line") {
        const isRestart = ed.doc.start2 && ed.doc.start2.x === tile[0] && ed.doc.start2.y === tile[1] && ed.doc.start2.z === tile[2];
        const r = el("button", { type: "button", class: "btn btn-sm", "aria-pressed": String(!!isRestart), disabled: ed.locked }, isRestart ? "This is the restart tile" : "Make this the restart tile");
        r.addEventListener("click", () => ed.edit("restart", (d) => (isRestart ? L.clearStart(d, "start2") : L.setStart(d, tile, "start2"))));
        group.appendChild(r);
      }
      box.appendChild(group);
    }

    function floorChangeOnTile(tile, box) {
      const have = ed.doc.elements.find((e) => e.type === D.FLOOR_CHANGE && e.tile.join() === tile.join());
      if (ed.doc.size.floors < 2) return;
      if (have) {
        box.appendChild(floorChangeControl(have));
        return;
      }
      const b = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked, "data-add-floor-change": "" }, "Make this tile change floor");
      b.addEventListener("click", () => ed.edit("floor change", (d) => {
        if (d.league === "line" && !L.tileAt(d, tile)) throw new D.PlacementError("Place a tile there first.");
        P.setFloorChange(d, tile, tile[2] === 0 ? 1 : 0);
      }));
      box.appendChild(b);
      const partner = D.partners(ed.doc).find((p) => p.tile.join() === tile.join());
      if (partner) box.appendChild(el("p", { class: "inspector-note muted" }, "This tile is the other end of the floor change on floor " + (partner.back + 1) + "."));
    }

    function whyBox(tile, box) {
      if (ed.doc.league !== "maze") return;
      const a = ed.derived("maze", (d) => root.RCJMazeOverlay.analyse(d));
      const why = root.RCJMazeOverlay.why(a, ed.doc, tile);
      const p = el("p", { class: "inspector-why", "data-why": why.kind }, why.text);
      box.appendChild(p);
      ed.why = why;
      ed.emit("why");
    }

    function lineTilePanel(tile, box) {
      const found = L.tileAt(ed.doc, tile);
      if (!found) {
        box.appendChild(el("p", { class: "muted" }, "No tile here. Pick a design and use the Tile tool."));
        return;
      }
      const design = ed.doc.tile_set.designs[found.design];
      box.appendChild(row("Design", el("p", { class: "inspector-value" }, design.name || found.design),
        design.role !== "normal" ? "A " + design.role + " tile: exactly one connection." : (design.zone ? "Evacuation zone." : "")));
      box.appendChild(el("p", { class: "inspector-note", "data-tile-turn": "" }, "Turned " + found.rotation + "°" + (found.mirror ? ", mirrored" : "")));
      const actions = el("div", { class: "inspector-actions d-flex flex-wrap gap-2" });
      [["Turn right (R)", () => L.rotateTile(ed.doc, tile, 1), "turn"], ["Turn left (Shift+R)", () => L.rotateTile(ed.doc, tile, -1), "turn"], ["Mirror (M)", () => L.mirrorTile(ed.doc, tile), "mirror"]].forEach(([label, fn, name]) => {
        const b = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked, "data-act": name }, label);
        b.addEventListener("click", () => ed.edit(name, fn));
        actions.appendChild(b);
      });
      const remove = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked }, "Take the tile off");
      remove.addEventListener("click", () => ed.edit("remove tile", () => L.removeTile(ed.doc, tile)));
      actions.appendChild(remove);
      box.appendChild(actions);
      const links = design.links || [];
      if (links.length) {
        const have = ed.env.ruleInputs;
        const ul = el("ul", { class: "inspector-counts" });
        links.forEach((l) => {
          const missing = ed.env.ruleSet && have && !have.includes(l.input);
          const li = el("li", { "data-link": l.input }, l.count + " × " + (ed.env.inputNames && ed.env.inputNames[l.input] || l.input.replace(/^in_/, "").replace(/_/g, " ")));
          if (missing) li.appendChild(el("span", { class: "pill warn ms-2" }, "not available with the current rule set"));
          ul.appendChild(li);
        });
        box.appendChild(row("What the tile gives the rules", ul, "Printed on the tile; it comes from the tile library."));
      }
    }

    function tilePanel(tile) {
      const box = el("div", { class: "inspector-body", "data-panel": "tile" });
      box.appendChild(el("h3", { class: "inspector-title" }, "Tile " + (tile[0] + 1) + ", " + (tile[1] + 1)));
      box.appendChild(el("p", { class: "inspector-sub muted" }, ed.doc.size.floors > 1 ? "Floor " + (tile[2] + 1) : "One floor"));
      if (D.isHole(ed.doc, tile[0], tile[1])) {
        box.appendChild(el("p", { class: "muted" }, "Taken out of the map. Use the Shape tool to put it back."));
        return box;
      }
      if (ed.doc.league === "line") lineTilePanel(tile, box);
      whyBox(tile, box);
      const list = elementList(tile);
      if (list) box.appendChild(row("On this tile", list));
      startButtons(tile, box);
      floorChangeOnTile(tile, box);
      return box;
    }

    // --- a block -------------------------------------------------------------------------------

    function regionPanel(r) {
      const clip = Sel.collect(ed.doc, r);
      const box = el("div", { class: "inspector-body", "data-panel": "region" });
      box.appendChild(el("h3", { class: "inspector-title" }, clip.w + " × " + clip.h + " tiles"));
      const ul = el("ul", { class: "inspector-counts" });
      ul.appendChild(el("li", {}, clip.elements.length + " element" + (clip.elements.length === 1 ? "" : "s")));
      ul.appendChild(el("li", {}, clip.walls.length + " wall" + (clip.walls.length === 1 ? "" : "s")));
      if (ed.doc.league === "line") ul.appendChild(el("li", {}, clip.tiles.length + " tile" + (clip.tiles.length === 1 ? "" : "s")));
      box.appendChild(ul);
      const actions = el("div", { class: "inspector-actions d-flex flex-wrap gap-2" });
      [["Copy (Ctrl+C)", () => ed.keys.copy(false), false], ["Cut (Ctrl+X)", () => ed.keys.copy(true), true], ["Duplicate (Ctrl+D)", () => ed.keys.duplicate(), true], ["Delete", () => ed.keys.remove(), true]].forEach(([label, fn, edits]) => {
        const b = el("button", { type: "button", class: "btn btn-sm", disabled: edits && ed.locked }, label);
        b.addEventListener("click", fn);
        actions.appendChild(b);
      });
      box.appendChild(actions);
      box.appendChild(el("p", { class: "inspector-note muted" }, "Drag the block to move it, or nudge it with the arrow keys."));
      return box;
    }

    // --- the map -------------------------------------------------------------------------------

    function mapPanel() {
      const box = el("div", { class: "inspector-body", "data-panel": "map" });
      const d = ed.doc;
      box.appendChild(el("h3", { class: "inspector-title" }, "The map"));
      box.appendChild(el("p", { class: "inspector-sub muted" }, d.size.width + " × " + d.size.length + " tiles, " + d.size.floors + " floor" + (d.size.floors === 1 ? "" : "s") + (d.holes.length ? ", " + d.holes.length + " taken out" : "")));
      if (d.league === "maze") {
        const a = ed.derived("maze", (m) => root.RCJMazeOverlay.analyse(m));
        box.appendChild(el("p", { class: "inspector-note", "data-overlay-summary": "" }, root.RCJMazeOverlay.summary(a)));
      }
      const sizing = el("div", { class: "inspector-size" });
      D.SIDES.forEach((side) => {
        const row2 = el("div", { class: "inspector-size-row d-flex gap-1 align-items-center" });
        row2.appendChild(el("span", { class: "inspector-note" }, words(side) + ":"));
        [[1, "+ " + (side === "north" || side === "south" ? "row" : "column")], [-1, "− " + (side === "north" || side === "south" ? "row" : "column")]].forEach(([delta, label]) => {
          const b = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked, "data-resize": side + (delta > 0 ? "+" : "-") }, label);
          b.addEventListener("click", () => ed.edit("resize", (m) => P.resize(m, side, delta)) && ed.emit("view"));
          row2.appendChild(b);
        });
        sizing.appendChild(row2);
      });
      const floors = el("div", { class: "inspector-size-row d-flex gap-1 align-items-center" });
      floors.appendChild(el("span", { class: "inspector-note" }, "Floors:"));
      [[1, "+ floor"], [-1, "− floor"]].forEach(([delta, label]) => {
        const b = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked, "data-floors": delta > 0 ? "+" : "-" }, label);
        b.addEventListener("click", () => ed.edit("floors", (m) => P.resizeFloors(m, delta)));
        floors.appendChild(b);
      });
      sizing.appendChild(floors);
      box.appendChild(row("Size", sizing, "Rows and columns are added or taken off at the border, on every floor."));
      box.appendChild(el("p", { class: "inspector-note muted" }, E.tools.TOOLS[ed.tool].hint));
      return box;
    }

    // --- render --------------------------------------------------------------------------------

    function render() {
      ed.why = null;
      const s = ed.selection;
      let panel;
      const focus = document.activeElement && host.contains(document.activeElement) ? document.activeElement : null;
      const keep = focus && focus.matches("input") ? { name: focus.getAttribute("aria-label"), at: focus.selectionStart } : null;
      if (s && s.kind === "element" && ed.element(s.id)) panel = elementPanel(ed.element(s.id));
      else if (s && s.kind === "region" && s.z === ed.floor) {
        const r = Sel.rectOf(s);
        panel = r.x0 === r.x1 && r.y0 === r.y1 ? tilePanel([r.x0, r.y0, ed.floor]) : regionPanel(r);
      } else panel = mapPanel();
      host.replaceChildren(panel);
      if (keep && keep.name) {
        const again = host.querySelector('input[aria-label="' + keep.name + '"]');
        if (again) { again.focus(); try { again.setSelectionRange(keep.at, keep.at); } catch (e) { /* a number box has no caret */ } }
      }
    }

    ["select", "change", "floor", "tool"].forEach((n) => ed.on(n, render));
    ed.on("live", () => {});
    render();
    return { render };
  }

  E.inspector = { mount, fieldsOf };
})(this);
