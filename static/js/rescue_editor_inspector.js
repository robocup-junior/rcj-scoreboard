/*
 * What an info card shows (rescue_editor_cards.js holds the cards): the panel of a clicked element,
 * tile or block, drawn from the type's fields. An element shows its
 * type, its options with their pictures (the rings of a cognitive target under them), where it sits
 * (with the turn buttons for a wall or corner), the linked rule set input's map-side fields when it
 * has no options (they appear on their own; a field the link fixes is hidden; `tile` is computed and
 * read only) and the type's fields (how many; those of older types). Effects come from the type,
 * never from a name. A selected tile shows what is
 * on it, why it is linear or floating (Maze) and its design (Line); a block shows what it holds.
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
  const WALL_NAMES = { north: gettext("North wall"), east: gettext("East wall"), south: gettext("South wall"), west: gettext("West wall") };

  const el = (...a) => root.rcj.el(...a);

  // What a Line tile design's role is called (rescue/maps/tile_library/connections.py ROLE_NAMES).
  const TILE_ROLES = { start: gettext("Start tile"), end: gettext("End tile") };
  const tileRoleName = (role) => TILE_ROLES[role] || words(String(role).replace(/_/g, " "));

  function words(s) {
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
  }

  // The fields the inspector draws for an element of `type`: the type's own (the rings are drawn
  // with the options), and the linked input's map-side fields that the type does not fix, does not
  // define itself and does not give with its options.
  function fieldsOf(ed, type) {
    const own = type.fields.filter((f) => f.kind !== "rings" || !D.ringRule(type));
    const have = new Set(type.fields.map((f) => f.key));
    const options = (type.options || []).length > 0;
    const out = own.map((f) => ({ field: f, source: "hand" }));
    const link = type.link;
    const input = link && ed.env.inputs && ed.env.inputs[link.input];
    if (input) {
      input.fields.forEach((f) => {
        if (have.has(f.key) || (link.values && f.key in link.values)) return;
        // the map side of a type with options is what its option says, even "not in the rules"
        if (f.source === "map" && !options) out.push({ field: f, source: "input" });
        else if (f.source === "computed") out.push({ field: f, source: "computed" });
      });
    }
    return out;
  }

  function mount(ed) {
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
        const text = !a.hasStart ? gettext("worked out once there is a start tile") : a.linear.has(k) ? pgettext("map tile", "Linear") : pgettext("map tile", "Floating");
        return row(f.label, el("p", { class: "inspector-value", "data-computed": f.key }, text), gettext("Worked out from the walls; you can't set it."));
      }
      if (f.kind === "choice") {
        const items = (f.options || []).map((o) => (typeof o === "string" ? { key: o, label: words(o) } : o));
        const current = value === undefined ? items[0] && items[0].key : value;
        return row(f.label, buttons(items, current, (k) => set(element, f.key, k), locked));
      }
      if (f.kind === "tick") {
        const b = el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(!!value), disabled: locked }, value ? gettext("Yes") : gettext("No"));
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
        return row(f.label, input, f.show_on_map ? gettext("Shown on the map.") : "");
      }
      return row(f.label, el("p", { class: "inspector-value" }, value === undefined ? "—" : String(value)), gettext("This site does not know this kind of field; it is kept as it is."));
    }

    // The type's options, each with its picture: picking one draws its rings when it has any.
    function optionsControl(element, type) {
      const current = D.optionOf(type, element);
      const ring = D.ringRule(type);
      const group = el("div", { class: "inspector-choice", role: "group", "aria-label": gettext("Option") });
      type.options.forEach((o) => {
        const b = el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(current.id === o.id), "data-option": o.id, disabled: ed.locked });
        const picture = E.draw.svg("svg", { viewBox: "-16 -16 32 32", class: "inspector-picture", "aria-hidden": "true" });
        const shown = { option: o.id, attrs: {} };
        if (ring && D.hasRings(o)) shown.attrs[ring.key] = current.id === o.id ? element.attrs[ring.key] : D.ringsOf(type, o);
        picture.appendChild(E.draw.glyph(type, shown, 14));
        b.append(picture, o.name);
        b.addEventListener("click", () => ed.edit("option", (d) => {
          const e = d.elements.find((x) => x.id === element.id);
          e.option = o.id;
          if (ring && D.hasRings(o)) e.attrs[ring.key] = D.ringsOf(type, o, Math.random, e.attrs[ring.key]) || e.attrs[ring.key];
        }));
        group.appendChild(b);
      });
      return row(gettext("Option"), group);
    }

    // The five rings of the picked option; a ring changed by hand picks the option the rings give.
    function ringsControl(element, type) {
      const ring = D.ringRule(type);
      if (!ring || !D.hasRings(D.optionOf(type, element))) return null;
      const holder = el("div");
      const pattern = Array.isArray(element.attrs[ring.key]) ? element.attrs[ring.key] : rings.blank(ring.rule);
      rings.mount(holder, {
        rings: pattern, rule: ring.rule, disabled: ed.locked,
        onChange: (next) => ed.edit("rings", (d) => {
          const e = d.elements.find((x) => x.id === element.id);
          e.attrs[ring.key] = next;
          const read = D.optionOfRings(type, next);
          if (read) e.option = read.id;
        }),
      });
      return row(gettext("Rings"), holder, D.optionOfRings(type, pattern) ? "" : gettext("No option has these rings: change them or pick an option again."));
    }

    // --- an element ----------------------------------------------------------------------------

    function elementPanel(element) {
      const type = ed.type(element.type);
      const box = el("div", { class: "inspector-body", "data-panel": "element" });
      if (!type) {
        box.appendChild(el("p", { class: "inspector-unlinked" }, gettext("This element's type is not on the map any more.")));
        return box;
      }
      const head = el("h3", { class: "inspector-title" }, type.name);
      box.appendChild(head);
      const [x, y, z] = element.tile;
      const spot = ed.doc.size.floors > 1 ? gettext("Tile %(x)s, %(y)s, floor %(floor)s") : gettext("Tile %(x)s, %(y)s");
      box.appendChild(el("p", { class: "inspector-sub muted" }, interpolate(spot, { x: x + 1, y: y + 1, floor: z + 1 }, true) + (type.group ? " · " + type.group : "")));
      if (!type.link && type.id !== D.FLOOR_CHANGE) box.appendChild(el("p", { class: "inspector-note muted" }, gettext("Map only: it scores nothing.")));
      else if (type.link && ed.env.ruleSet && !(ed.env.inputs && ed.env.inputs[type.link.input])) {
        box.appendChild(el("p", { class: "inspector-unlinked" }, gettext("Not linked: the rules of this stage have no input for it, so it scores nothing here.")));
      }
      if (D.optionOf(type, element)) {
        box.appendChild(optionsControl(element, type));
        const five = ringsControl(element, type);
        if (five) box.appendChild(five);
      }
      const k = D.whereKey(type);
      if (k) {
        const list = k === "wall" ? D.SIDES : D.CORNERS;
        const free = (w) => w === element[k] || !D.elementsOn(ed.doc, element.tile).some((e) => e[k] === w);
        const items = list.map((w) => ({ key: w, label: k === "wall" ? WALL_NAMES[w] : D.WHERE_NAMES[w].toUpperCase() }));
        const group = buttons(items, element[k], (w) => ed.edit("turn", (d) => P.setDirection(d, element.id, w)), ed.locked);
        group.querySelectorAll("button").forEach((b) => { if (!free(b.dataset.value)) b.setAttribute("aria-disabled", "true"); });
        box.appendChild(row(k === "wall" ? gettext("On the wall") : gettext("In the corner"), group, gettext("Turn it with R, or drag the dial round the tile.")));
      }
      if (type.id === D.FLOOR_CHANGE) box.appendChild(floorChangeControl(element));
      fieldsOf(ed, type).filter((e) => !(type.id === D.FLOOR_CHANGE && e.field.key === "to")).forEach((entry) => box.appendChild(fieldControl(element, type, entry)));
      const actions = el("div", { class: "inspector-actions d-flex gap-2" });
      const del = el("button", { type: "button", class: "btn btn-sm", "data-delete": "", disabled: ed.locked }, gettext("Delete"));
      del.addEventListener("click", () => ed.keys.remove());
      actions.appendChild(del);
      box.appendChild(actions);
      return box;
    }

    // The floor change's own panel: the target floor as buttons, and the partner it makes.
    function floorChangeControl(element) {
      const items = [];
      for (let f = 0; f < ed.doc.size.floors; f += 1) if (f !== element.tile[2]) items.push({ key: String(f), label: interpolate(gettext("Floor %(floor)s"), { floor: f + 1 }, true) });
      const wrap = row(gettext("Leads to"), buttons(items, String(element.attrs.to), (k) => set(element, "to", Number(k), "change the target floor"), ed.locked), // not translated
        gettext("The same tile on the other floor is linked to it automatically: it is shown there, never stored twice."));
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
        const b = el("button", { type: "button", class: "btn btn-sm", "data-element": e.id }, (t ? t.name : e.type) + (D.whereOf(e) ? " (" + D.WHERE_NAMES[D.whereOf(e)] + ")" : ""));
        b.addEventListener("click", () => ed.select({ kind: "element", id: e.id }));
        li.appendChild(b);
        ul.appendChild(li);
      });
      return ul;
    }

    function floorChangeOnTile(tile, box) {
      const have = ed.doc.elements.find((e) => e.type === D.FLOOR_CHANGE && e.tile.join() === tile.join());
      if (ed.doc.size.floors < 2) return;
      if (have) {
        box.appendChild(floorChangeControl(have));
        return;
      }
      const b = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked, "data-add-floor-change": "" }, gettext("Make this tile change floor"));
      b.addEventListener("click", () => ed.edit("floor change", (d) => {
        if (d.league === "line" && !L.tileAt(d, tile)) throw new D.PlacementError(gettext("Place a tile there first."));
        P.setFloorChange(d, tile, tile[2] === 0 ? 1 : 0);
      }));
      box.appendChild(b);
      const partner = D.partners(ed.doc).find((p) => p.tile.join() === tile.join());
      if (partner) box.appendChild(el("p", { class: "inspector-note muted" }, interpolate(gettext("This tile is the other end of the floor change on floor %(floor)s."), { floor: partner.back + 1 }, true)));
    }

    function whyBox(tile, box) {
      if (ed.doc.league !== "maze") return;
      const a = ed.derived("maze", (d) => root.RCJMazeOverlay.analyse(d));
      const why = root.RCJMazeOverlay.why(a, ed.doc, tile);
      const p = el("p", { class: "inspector-why", "data-why": why.kind }, why.text);
      box.appendChild(p);
      // The map marks the chain of walls for the card the selection is on.
      const s = ed.selection;
      if (s && s.kind === "region" && s.x0 === tile[0] && s.y0 === tile[1] && s.x1 === tile[0] && s.y1 === tile[1]) {
        ed.why = why;
        ed.emit("why");
      }
    }

    function lineTilePanel(tile, box) {
      const found = L.tileAt(ed.doc, tile);
      if (!found) {
        box.appendChild(el("p", { class: "muted" }, gettext("No tile here. Pick a design and use the Tile tool.")));
        return;
      }
      const design = ed.doc.tile_set.designs[found.design];
      box.appendChild(row(gettext("Design"), el("p", { class: "inspector-value" }, design.name || found.design),
        design.role !== "normal" ? interpolate(gettext("%(role)s: exactly one connection."), { role: tileRoleName(design.role) }, true) : ""));
      box.appendChild(el("p", { class: "inspector-note", "data-tile-turn": "" }, interpolate(found.mirror ? gettext("Turned %(degrees)s°, mirrored") : gettext("Turned %(degrees)s°"), { degrees: found.rotation }, true)));
      const actions = el("div", { class: "inspector-actions d-flex flex-wrap gap-2" });
      [[gettext("Turn right (R)"), () => L.rotateTile(ed.doc, tile, 1), "turn"], [gettext("Turn left (Shift+R)"), () => L.rotateTile(ed.doc, tile, -1), "turn"], [gettext("Mirror (M)"), () => L.mirrorTile(ed.doc, tile), "mirror"]].forEach(([label, fn, name]) => {
        const b = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked, "data-act": name }, label);
        b.addEventListener("click", () => ed.edit(name, fn));
        actions.appendChild(b);
      });
      const remove = el("button", { type: "button", class: "btn btn-sm", disabled: ed.locked }, gettext("Take the tile off"));
      remove.addEventListener("click", () => ed.edit("remove tile", () => L.removeTile(ed.doc, tile)));
      actions.appendChild(remove);
      box.appendChild(actions);
      const links = design.links || [];
      if (links.length) {
        const have = ed.env.ruleInputs;
        const ul = el("ul", { class: "inspector-counts" });
        links.forEach((l) => {
          const missing = ed.env.ruleSet && have && !have.includes(l.input);
          const inputLabel = ed.env.inputs && ed.env.inputs[l.input] && ed.env.inputs[l.input].name;
          const li = el("li", { "data-link": l.input }, l.count + " × " + (inputLabel || l.input.replace(/^in_/, "").replace(/_/g, " ")));
          if (missing) li.appendChild(el("span", { class: "pill warn ms-2" }, gettext("not available with the current rule set")));
          ul.appendChild(li);
        });
        box.appendChild(row(gettext("What the tile gives the rules"), ul, gettext("Printed on the tile; it comes from the tile library.")));
      }
    }

    function tilePanel(tile) {
      const box = el("div", { class: "inspector-body", "data-panel": "tile" });
      box.appendChild(el("h3", { class: "inspector-title" }, interpolate(gettext("Tile %(x)s, %(y)s"), { x: tile[0] + 1, y: tile[1] + 1 }, true)));
      box.appendChild(el("p", { class: "inspector-sub muted" }, ed.doc.size.floors > 1 ? interpolate(gettext("Floor %(floor)s"), { floor: tile[2] + 1 }, true) : gettext("One floor")));
      if (D.isHole(ed.doc, tile[0], tile[1])) {
        box.appendChild(el("p", { class: "muted" }, gettext("Taken out of the map. Use the Shape tool to put it back.")));
        return box;
      }
      if (ed.doc.league === "line") lineTilePanel(tile, box);
      whyBox(tile, box);
      const list = elementList(tile);
      if (list) box.appendChild(row(gettext("On this tile"), list));
      floorChangeOnTile(tile, box);
      return box;
    }

    // --- a block -------------------------------------------------------------------------------

    function regionPanel(r) {
      const clip = Sel.collect(ed.doc, r);
      const box = el("div", { class: "inspector-body", "data-panel": "region" });
      box.appendChild(el("h3", { class: "inspector-title" }, interpolate(gettext("%(width)s × %(length)s tiles"), { width: clip.w, length: clip.h }, true)));
      const ul = el("ul", { class: "inspector-counts" });
      const count = (text, n) => ul.appendChild(el("li", {}, interpolate(text, { count: n }, true)));
      count(ngettext("%(count)s element", "%(count)s elements", clip.elements.length), clip.elements.length);
      count(ngettext("%(count)s wall", "%(count)s walls", clip.walls.length), clip.walls.length);
      if (ed.doc.league === "line") count(ngettext("%(count)s tile", "%(count)s tiles", clip.tiles.length), clip.tiles.length);
      box.appendChild(ul);
      const actions = el("div", { class: "inspector-actions d-flex flex-wrap gap-2" });
      [[gettext("Copy (Ctrl+C)"), () => ed.keys.copy(false), false], [gettext("Cut (Ctrl+X)"), () => ed.keys.copy(true), true], [gettext("Duplicate (Ctrl+D)"), () => ed.keys.duplicate(), true], [gettext("Delete"), () => ed.keys.remove(), true]].forEach(([label, fn, edits]) => {
        const b = el("button", { type: "button", class: "btn btn-sm", disabled: edits && ed.locked }, label);
        b.addEventListener("click", fn);
        actions.appendChild(b);
      });
      box.appendChild(actions);
      box.appendChild(el("p", { class: "inspector-note muted" }, gettext("Drag the block to move it, or nudge it with the arrow keys.")));
      return box;
    }

    return { elementPanel, tilePanel, regionPanel };
  }

  E.inspector = { mount, fieldsOf, tileRoleName };
})(this);

/*
 * The info cards: clicking an element, a tile or a block with the Select tool opens a small card beside
 * it on the map, showing what the inspector panels (rescue_editor_inspector.js) draw. A card is dragged
 * by its title and closed by its x; a click outside the map closes them all. Several element cards can be
 * open to compare; a tile or block card is replaced by the next one. The card of a deleted element
 * closes, a card of another floor waits hidden until that floor is shown again.
 *
 * Browser: window.RCJEditor.cards.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const T = 100; // tile size in world units (rescue_editor_view.js)
  const GAP = 10;
  const Sel = E.selection;

  function mount(ed, stage, panels) {
    const cards = [];
    let top = 5;

    const keyOf = (s) => (s.kind === "element" ? "e:" + s.id : "r:" + s.z + ":" + [s.x0, s.y0, s.x1, s.y1].join(","));

    function targetPanel(c) {
      const s = c.target;
      if (s.kind === "element") {
        const element = ed.element(s.id);
        return element ? panels.elementPanel(element) : null;
      }
      const r = Sel.rectOf(s);
      return r.x0 === r.x1 && r.y0 === r.y1 ? panels.tilePanel([r.x0, r.y0, s.z]) : panels.regionPanel(r);
    }

    function floorOf(s) {
      if (s.kind === "region") return s.z;
      const e = ed.element(s.id);
      return e ? e.tile[2] : ed.floor;
    }

    // Fill the card from what is selected now, keeping the cursor of a box being typed in.
    function refresh(c) {
      const body = targetPanel(c);
      if (!body) return false;
      const focus = document.activeElement && c.node.contains(document.activeElement) ? document.activeElement : null;
      const keep = focus && focus.matches("input") ? { name: focus.getAttribute("aria-label"), at: focus.selectionStart } : null;
      // a picked option or ring colour keeps the keyboard's place
      const picked = focus && ["data-option", "data-ring", "data-colour"].find((a) => focus.hasAttribute(a));
      const button = picked && "[" + picked + '="' + focus.getAttribute(picked) + '"]';
      // a colour swatch shows only while its ring is picked: pick it again after the redraw
      const ring = picked === "data-colour" && c.body.querySelector('.rings-ring[aria-pressed="true"]')?.getAttribute("data-ring");
      const title = body.querySelector(".inspector-title");
      c.title.replaceChildren(title || "");
      c.body.replaceChildren(body);
      c.node.setAttribute("aria-label", title ? title.textContent : gettext("Info"));
      if (keep && keep.name) {
        const again = c.body.querySelector('input[aria-label="' + CSS.escape(keep.name) + '"]');
        if (again) { again.focus(); try { again.setSelectionRange(keep.at, keep.at); } catch (e) { /* a number box has no caret */ } }
      }
      if (ring) c.body.querySelector('.rings-ring[data-ring="' + ring + '"]')?.click();
      if (button) c.body.querySelector(button)?.focus();
      return true;
    }

    function close(c) {
      c.node.remove();
      cards.splice(cards.indexOf(c), 1);
    }

    function closeAll() {
      cards.slice().forEach(close);
    }

    // Close a card the reader is in (x, Escape) and put the focus back where the card was opened from.
    function dismiss(c) {
      close(c);
      const back = c.target.kind === "element" && cards.includes(c.from) && c.from.node.querySelector('[data-element="' + CSS.escape(c.target.id) + '"]');
      (back || stage.querySelector(".med-svg")).focus({ preventScroll: true });
    }

    // A card opened from another card takes the focus: the button that opened it is drawn anew.
    function enter(c, from) {
      if (!from || from === c) return;
      c.from = from;
      // never a field (shortcuts are off in one) or Delete
      (c.body.querySelector('[data-option][aria-pressed="true"]:not([disabled])') || c.node.querySelector(".med-card-close")).focus({ preventScroll: true });
    }

    function raise(c) {
      top += 1;
      c.node.style.zIndex = String(top);
    }

    function place(c, s) {
      const v = ed.view;
      const r = s.kind === "element" ? (() => { const e = ed.element(s.id); return { x0: e.tile[0], y0: e.tile[1], x1: e.tile[0], y1: e.tile[1] }; })() : Sel.rectOf(s);
      const right = v.ox + (r.x1 + 1) * T * v.scale;
      const left = v.ox + r.x0 * T * v.scale;
      const y = v.oy + r.y0 * T * v.scale;
      const w = c.node.offsetWidth;
      const h = c.node.offsetHeight;
      let x = right + GAP;
      if (x + w > stage.clientWidth) x = left - GAP - w;
      moveTo(c, x, y, w, h);
    }

    function moveTo(c, x, y, w, h) {
      const width = w || c.node.offsetWidth;
      const height = h || c.node.offsetHeight;
      c.node.style.left = Math.max(0, Math.min(stage.clientWidth - width, x)) + "px";
      c.node.style.top = Math.max(0, Math.min(stage.clientHeight - height, y)) + "px";
    }

    function drag(c, ev) {
      if (ev.button !== 0 || ev.target.closest("button")) return;
      const head = ev.currentTarget;
      const start = { x: ev.clientX, y: ev.clientY, left: c.node.offsetLeft, top: c.node.offsetTop };
      head.setPointerCapture(ev.pointerId);
      const move = (e) => moveTo(c, start.left + e.clientX - start.x, start.top + e.clientY - start.y);
      const up = () => {
        head.removeEventListener("pointermove", move);
        head.removeEventListener("pointerup", up);
        head.removeEventListener("pointercancel", up);
      };
      head.addEventListener("pointermove", move);
      head.addEventListener("pointerup", up);
      head.addEventListener("pointercancel", up);
    }

    function open(s) {
      const key = keyOf(s);
      const from = cards.find((x) => x.node.contains(document.activeElement));
      let c = cards.find((x) => x.key === key);
      if (s.kind === "region") cards.filter((x) => x.target.kind === "region" && x !== c).forEach(close);
      if (c) {
        c.target = s;
        refresh(c);
        raise(c);
        enter(c, from);
        return;
      }
      const node = document.createElement("div");
      node.className = "med-card";
      node.setAttribute("role", "dialog");
      node.dataset.card = s.kind;
      const head = document.createElement("div");
      head.className = "med-card-head";
      const title = document.createElement("div");
      title.className = "med-card-title";
      const x = document.createElement("button");
      x.type = "button";
      x.className = "btn btn-sm med-card-close";
      x.setAttribute("aria-label", gettext("Close"));
      x.textContent = "×";
      head.append(title, x);
      const body = document.createElement("div");
      body.className = "med-card-body";
      node.append(head, body);
      c = { key, target: s, node, title, body };
      x.addEventListener("click", () => dismiss(c));
      head.addEventListener("pointerdown", (ev) => { raise(c); drag(c, ev); });
      node.addEventListener("pointerdown", () => raise(c));
      if (!refresh(c)) return;
      cards.push(c);
      stage.appendChild(node);
      raise(c);
      place(c, s);
      enter(c, from);
    }

    ed.on("select", () => {
      ed.why = null;
      const s = ed.selection;
      if (s && ed.tool === "select" && (s.kind === "element" || s.z === ed.floor)) open(s);
      cards.forEach((c) => { if (c.target.kind === "region") refresh(c); });
    });
    const showFloor = () => cards.forEach((c) => { c.node.hidden = floorOf(c.target) !== ed.floor; });
    ed.on("change", () => {
      cards.slice().forEach((c) => { if (!refresh(c)) close(c); });
      showFloor();
    });
    ed.on("floor", showFloor);
    document.addEventListener("pointerdown", (ev) => {
      if (cards.length && !stage.contains(ev.target)) closeAll();
    });

    ed.cards = { closeAll, dismiss, of: (node) => cards.find((c) => c.node.contains(node)), count: () => cards.length };
  }

  E.cards = { mount };
})(this);
