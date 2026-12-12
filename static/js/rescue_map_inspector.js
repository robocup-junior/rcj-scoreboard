/*
 * The docked inspector of the map builders. What it shows for a selected element is drawn from the
 * attributes its element type declares (`type.attributes`), by kind: a choice as buttons (a victim's
 * state as faces with the words), a number, a tick, the rings of a cognitive target with their
 * generator; a computed attribute is a read-only line; an attribute whose kind it does not know is
 * read-only text, never an error. It knows no attribute by name. An element whose type the rules
 * do not have is shown as "not linked", kept and removable.
 *
 * `core`: { state(), commit(label, fn), say(text, isError), selectElement(id), selectTile(tile) }.
 * On a Line map the state's `kit` (rescue_line_view.js) draws the panel of a selected tile
 * (kit.inspect(host, S, tile, { heading, field, readOnly, words, el })).
 *
 * Browser: window.RCJMapInspector.
 */
(function (root) {
  "use strict";

  const M = root.RCJMapModel;
  const Marks = root.RCJMapMarks;
  const Rings = root.RCJRings;
  const Sel = root.RCJMapSelection;

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      if (k === "class") node.className = attrs[k];
      else node.setAttribute(k, attrs[k]);
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function words(s) {
    return s ? String(s).charAt(0).toUpperCase() + String(s).slice(1) : "";
  }

  function field(label, control, id) {
    const row = el("div", { class: "inspector-field" });
    const text = el("label", { class: "inspector-label" }, label);
    if (id) text.setAttribute("for", id);
    row.append(text, control);
    return row;
  }

  function readOnly(label, value, note) {
    const row = el("div", { class: "inspector-field inspector-readonly" });
    row.append(el("span", { class: "inspector-label" }, label), el("span", { class: "inspector-value" }, value));
    if (note) row.append(el("span", { class: "muted inspector-note" }, note));
    return row;
  }

  function create(host, core) {
    function render() {
      const focused = document.activeElement && host.contains(document.activeElement) ? document.activeElement.dataset.focus : null;
      const S = core.state();
      host.replaceChildren();
      const selected = S.selectedElement && S.doc.elements.find((e) => e.id === S.selectedElement);
      if (selected) elementPanel(S, selected);
      else if (S.selection) blockPanel(S);
      else idlePanel(S);
      if (focused) {
        const again = host.querySelector('[data-focus="' + focused + '"]');
        if (again) again.focus();
      }
    }

    function heading(text, sub) {
      host.append(el("h3", { class: "panel-title inspector-title" }, text));
      if (sub) host.append(el("p", { class: "muted inspector-sub" }, sub));
    }

    function idlePanel(S) {
      heading("Inspector");
      host.append(
        el("p", { class: "muted" }, "Click an element on the map to change what it is. Select a tile for its floor change and start tile. The Element tool places new ones.")
      );
      const counts = {};
      S.doc.elements.forEach((e) => { counts[e.type] = (counts[e.type] || 0) + (Number.isInteger((e.attrs || {}).count) ? e.attrs.count : 1); });
      const list = el("ul", { class: "inspector-counts" });
      Object.keys(counts).forEach((id) => {
        const t = S.types[id];
        list.append(el("li", {}, (t ? t.name : id + " (not linked)") + ": " + counts[id]));
      });
      if (list.children.length) host.append(el("h4", { class: "map-elements-sub" }, "On this map"), list);
    }

    function blockPanel(S) {
      const r = S.selection;
      const tiles = Sel.tilesOf(r);
      if (tiles.length === 1) return tilePanel(S, tiles[0]);
      heading("Block of tiles", (r.x1 - r.x0 + 1) + " × " + (r.y1 - r.y0 + 1) + " tiles on floor " + r.z);
      host.append(
        el("p", { class: "muted" }, "Ctrl+C copies, Ctrl+X cuts, Ctrl+V pastes at the selected corner, R turns it a quarter, Delete clears it, Alt+Arrow moves it. The start tile stays where it is.")
      );
      return null;
    }

    function tilePanel(S, tile) {
      if (S.kit) return S.kit.inspect(host, S, tile, { heading, field, readOnly, words, el });
      const doc = S.doc;
      heading("Tile " + M.tileName(tile));
      const start = el("button", { type: "button", class: "btn btn-sm", "aria-pressed": String(M.isStart(doc, tile)), "data-focus": "start" }, M.isStart(doc, tile) ? "This is the start tile" : "Make this the start tile");
      start.addEventListener("click", () => {
        if (M.isStart(doc, tile)) core.commit("Clear the start tile", (d) => M.clearStart(d));
        else core.commit("Set the start tile", (d, types) => M.setStart(d, types, tile));
      });
      host.append(field("Start", start));
      if (doc.size.floors > 1) {
        const pick = el("select", { id: "inspector-floor", "data-focus": "floor" });
        pick.append(el("option", { value: "" }, "No floor change"));
        for (let f = 0; f < doc.size.floors; f += 1) if (f !== tile[2]) pick.append(el("option", { value: String(f) }, "Leads to floor " + f));
        const now = M.stairsOf(doc, tile);
        pick.value = now === null ? "" : String(now);
        pick.addEventListener("change", () => core.commit("Change the floor change", (d) => M.setStairs(d, tile, pick.value === "" ? null : Number(pick.value))));
        host.append(field("Floor change", pick, "inspector-floor"));
      }
      const here = M.elementsOn(doc, tile);
      host.append(el("h4", { class: "map-elements-sub" }, "On this tile"));
      if (!here.length) host.append(el("p", { class: "muted" }, "Nothing placed here."));
      const list = el("ul", { class: "inspector-counts" });
      here.forEach((e) => {
        const item = el("li");
        const open = el("button", { type: "button", class: "btn btn-sm", "data-focus": "el-" + e.id }, Marks.describe(S.types[e.type], e, Rings) + (e.edge ? ", " + e.edge + " edge" : ""));
        open.addEventListener("click", () => core.selectElement(e.id));
        item.append(open);
        list.append(item);
      });
      host.append(list);
    }

    function elementPanel(S, element) {
      const type = S.types[element.type];
      const where = M.tileName(element.tile) + (element.edge ? ", " + element.edge + " edge" : "");
      heading(type ? type.name : "Not linked: " + element.type, "Tile " + where);
      if (!type) {
        host.append(el("p", { class: "inspector-unlinked" }, "The rules in force have no element type “" + element.type + "”. It stays on the map and can be removed."));
      } else {
        if (!S.kit) {
          const name = el("input", { type: "text", id: "inspector-name", maxlength: "60", "data-focus": "name" });
          name.value = (element.attrs && element.attrs.name) || "";
          name.addEventListener("change", () =>
            core.commit("Name the element", (d) => {
              const target = d.elements.find((e) => e.id === element.id);
              if (name.value.trim()) target.attrs.name = name.value.trim();
              else delete target.attrs.name;
            })
          );
          host.append(field("Name", name, "inspector-name"));
        }
        (type.attributes || []).forEach((attr) => attributeControl(S, element, attr));
      }
      const remove = el("button", { type: "button", class: "btn btn-sm btn-danger", "data-focus": "remove" }, "Remove from the map");
      remove.addEventListener("click", () => core.commit("Remove the element", (d) => {
        d.elements.splice(d.elements.findIndex((e) => e.id === element.id), 1);
      }, { selectedElement: null }));
      host.append(el("div", { class: "inspector-actions" }, ""));
      host.lastChild.append(remove);
    }

    function set(element, key, value, label) {
      core.commit(label, (d) => { d.elements.find((e) => e.id === element.id).attrs[key] = value; });
    }

    function attributeControl(S, element, attr) {
      const value = (element.attrs || {})[attr.key];
      const id = "inspector-" + attr.key;
      if (attr.source === "judge") {
        host.append(readOnly(attr.label || attr.key, "The judge enters this", "Not set on the map."));
      } else if (attr.kind === "computed") {
        const a = S.analysis;
        let text = "Not worked out";
        if (a && a.enabled && a.hasStart) text = a.linear.has(element.tile.join(",")) ? "Linear" : "Floating";
        else if (a && a.enabled) text = "Set a start tile first";
        host.append(readOnly(attr.label || attr.key, text, "Worked out from the walls; never stored."));
      } else if (attr.source === "rings" && attr.kind === "choice") {
        host.append(readOnly(attr.label || attr.key, words(value), "Read from the rings."));
      } else if (attr.kind === "choice") {
        host.append(choice(element, attr, value));
      } else if (attr.kind === "number") {
        const input = el("input", { type: "number", id, "data-focus": "n-" + attr.key });
        if (attr.min !== undefined) input.min = attr.min;
        if (attr.max !== undefined) input.max = attr.max;
        input.value = value === undefined ? "" : value;
        input.addEventListener("change", () => {
          const n = Number(input.value);
          if (input.value !== "" && Number.isFinite(n)) set(element, attr.key, n, "Change " + attr.key);
        });
        host.append(field(attr.label || attr.key, input, id));
      } else if (attr.kind === "tick") {
        const box = el("input", { type: "checkbox", id, "data-focus": "t-" + attr.key });
        box.checked = value === true;
        box.addEventListener("change", () => set(element, attr.key, box.checked, "Change " + attr.key));
        const row = el("div", { class: "inspector-field" });
        row.append(box, el("label", { for: id }, " " + (attr.label || attr.key)));
        host.append(row);
      } else if (attr.kind === "rings") {
        ringsControl(element, attr, value);
      } else {
        host.append(readOnly(attr.label || attr.key, value === undefined || value === null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value)));
      }
    }

    function choice(element, attr, value) {
      const group = el("div", { class: "inspector-choice", role: "group", "aria-label": attr.label || attr.key });
      (attr.options || []).forEach((option) => {
        const button = el("button", { type: "button", class: "btn inspector-option", "aria-pressed": String(option === value), "data-focus": "c-" + attr.key + "-" + option });
        const face = Marks.face(option);
        if (face) button.append(face);
        button.append(el("span", {}, words(option)));
        button.addEventListener("click", () => set(element, attr.key, option, "Change " + attr.key));
        group.append(button);
      });
      return field(attr.label || attr.key, group);
    }

    function ringsControl(element, attr, value) {
      const box = el("div", { class: "inspector-rings" });
      const rule = attr.rings;
      const rings = Array.isArray(value) && Rings.state(value, rule) !== null ? value : Rings.blank(rule);
      Rings.mount(box, {
        rings,
        rule,
        disabled: core.state().locked,
        onChange(next) {
          core.commit("Change the rings", (d) => {
            const attrs = d.elements.find((e) => e.id === element.id).attrs;
            attrs[attr.key] = next;
            if (attr.decides) attrs[attr.decides] = Rings.state(next, rule);
          });
        },
      });
      box.querySelectorAll("[data-ring]").forEach((b) => b.setAttribute("data-focus", "ring-" + b.dataset.ring));
      box.querySelectorAll("[data-generate]").forEach((b) => b.setAttribute("data-focus", "gen-" + b.dataset.generate));
      box.querySelectorAll("[data-regenerate]").forEach((b) => b.setAttribute("data-focus", "regen"));
      host.append(field(attr.label || attr.key, box));
    }

    return { render };
  }

  root.RCJMapInspector = { create };
})(this);
