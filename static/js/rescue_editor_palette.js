/*
 * The palette: every element type available to the map (its own and the rest of `environment.library`),
 * grouped, as chips to arm (the number keys pick the n-th chip); arming one the map does not hold yet
 * embeds a copy of it (with its source and hash) first. For a Line map also the tile designs of the
 * chosen tile set. The "Element groups" pick list hides the groups that are not ticked; the hidden
 * names are kept in this browser per map kind (localStorage), so a new group shows up by default.
 *
 * Browser: window.RCJEditor.palette.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;
  const S = E.draw.svg;

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => { if (attrs[k] !== false && attrs[k] !== undefined) node.setAttribute(k, attrs[k] === true ? "" : attrs[k]); });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function store() {
    try {
      return root.localStorage;
    } catch (e) {
      return null;
    }
  }

  function swatch(type) {
    const svg = S("svg", { viewBox: "-18 -18 36 36", class: "med-chip-glyph", "aria-hidden": "true" });
    if (type.placement === "fill") {
      S("rect", { x: -15, y: -15, width: 30, height: 30, rx: 3, fill: type.colour }, svg);
      if (type.icon) {
        const ic = E.draw.icon(type, 11, "#fff");
        svg.appendChild(ic);
      }
    } else {
      svg.appendChild(E.draw.glyph(type, null, 15, type.link && type.link.values && type.link.values.state));
    }
    return svg;
  }

  function designThumb(design, base) {
    const svg = S("svg", { viewBox: "0 0 300 300", class: "med-chip-design", "aria-hidden": "true" });
    svg.appendChild(E.draw.design(design, base));
    S("rect", { width: 300, height: 300, fill: "none", stroke: "#94a3b8", "stroke-width": 6 }, svg);
    return svg;
  }

  function mount(ed, host, page) {
    const where = { wall: "on a tile edge", corner: "in a corner", icon: "on a tile", fill: "paints a tile" };

    function chip(type, n) {
      const b = el("button", { type: "button", class: "btn med-chip", "data-arm": type.id, "aria-pressed": String(ed.armed === type.id) });
      b.style.setProperty("--swatch", type.colour);
      b.appendChild(swatch(type));
      const label = el("span", { class: "med-chip-label" });
      label.appendChild(el("span", { class: "med-chip-name" }, type.name));
      label.appendChild(el("span", { class: "med-chip-sub muted" }, where[type.placement] + (type.link ? "" : " · map only")));
      b.appendChild(label);
      if (n < 9) b.appendChild(el("kbd", {}, String(n + 1)));
      b.addEventListener("click", () => {
        if (!ed.type(type.id)) ed.edit("add type", (d) => P.addType(d, type));
        ed.arm(type.id);
      });
      return b;
    }

    // The map's types, then the library's that the map does not hold yet.
    function groups() {
      const out = new Map();
      const have = new Set(ed.doc.types.map((t) => t.id));
      const all = ed.doc.types.concat((ed.env.library || []).flatMap((g) => g.types).filter((t) => !have.has(t.id)));
      all.forEach((t) => {
        const g = t.group || (t.id === D.FLOOR_CHANGE ? "Built in" : "Other");
        (out.get(g) || out.set(g, []).get(g)).push(t);
      });
      return Array.from(out.entries());
    }

    // The groups the pick list hides, remembered per map kind in this browser (not in the map).
    const hiddenKey = `rcj-palette-hidden-groups-${ed.doc.league}`;
    const groupList = host.querySelector("[data-palette-groups] [data-picklist]");
    const known = groupList ? Array.from(groupList.querySelectorAll('input[name="palette_groups"]'), (b) => b.value) : [];
    let hidden = new Set();
    try {
      const kept = store();
      const saved = kept && JSON.parse(kept.getItem(hiddenKey));
      if (Array.isArray(saved)) hidden = new Set(saved.filter((g) => typeof g === "string"));
    } catch (e) { /* unreadable: show every group */ }
    if (groupList && groupList.picklist && hidden.size) groupList.picklist.set(known.filter((g) => !hidden.has(g)));
    if (groupList) {
      groupList.addEventListener("picklist:change", (ev) => {
        const ticked = new Set(ev.detail.values);
        // Names this map has no group for keep their stored choice.
        hidden = new Set([...hidden].filter((g) => !known.includes(g)).concat(known.filter((g) => !ticked.has(g))));
        try {
          const s = store();
          if (s) s.setItem(hiddenKey, JSON.stringify([...hidden]));
        } catch (e) { /* storage full or blocked: the choice lasts until the page closes */ }
        render();
        sync();
      });
    }

    function render() {
      const holder = host.querySelector("[data-palette-types]");
      holder.replaceChildren();
      let n = 0;
      const shown = groups().filter(([name]) => !hidden.has(name));
      if (!shown.length) holder.appendChild(el("p", { class: "muted" }, "No group picked."));
      shown.forEach(([name, list]) => {
        const box = el("div", { class: "med-group", "data-group": name });
        box.appendChild(el("p", { class: "med-group-name" }, name));
        list.forEach((t) => box.appendChild(chip(t, n++)));
        holder.appendChild(box);
      });
      if (ed.doc.league === "line") renderDesigns();
    }

    function renderDesigns() {
      const designs = host.querySelector("[data-palette-designs]");
      if (!designs) return;
      designs.replaceChildren();
      const palette = ed.env.palette || {};
      const ids = Object.keys(palette).filter((k) => !ed.env.tileSet || ed.env.tileSet === "all" || palette[k].tagged !== false);
      if (!ids.length) designs.appendChild(el("p", { class: "muted" }, ed.env.public ? "This site's tile library has no tiles yet." : "No tile designs in this tile set. Draw some in the tile library."));
      ids.forEach((id, i) => {
        const d = palette[id];
        const b = el("button", { type: "button", class: "btn med-chip med-design-chip", "data-design": id, "aria-pressed": String(ed.armedDesign === id), title: d.name });
        b.appendChild(designThumb(d, ed.env.tileBase || ""));
        const label = el("span", { class: "med-chip-label" });
        label.appendChild(el("span", { class: "med-chip-name" }, d.name || id));
        if (d.role && d.role !== "normal") label.appendChild(el("span", { class: "med-chip-sub muted" }, E.inspector.tileRoleName(d.role)));
        b.appendChild(label);
        if (ed.env.notes && ed.env.notes[id]) b.appendChild(el("span", { class: "pill warn", title: ed.env.notes[id].join("; ") }, "!"));
        if (i < 9 && ed.tool === "tile") b.appendChild(el("kbd", {}, String(i + 1)));
        b.addEventListener("click", () => ed.armDesign(id));
        designs.appendChild(b);
      });
    }

    function sync() {
      host.querySelectorAll("[data-arm]").forEach((b) => b.setAttribute("aria-pressed", String(ed.armed === b.dataset.arm && ed.tool !== "tile")));
      host.querySelectorAll("[data-design]").forEach((b) => b.setAttribute("aria-pressed", String(ed.armedDesign === b.dataset.design && ed.tool === "tile")));
      host.querySelectorAll("[data-arm]").forEach((b) => { b.hidden = false; });
      const tile = ed.tool === "tile";
      const typesBox = host.querySelector("[data-palette-types]");
      if (typesBox) typesBox.hidden = tile;
      const designsBox = host.querySelector("[data-palette-designs-box]");
      if (designsBox) designsBox.hidden = !tile;
    }

    // The tile set (Line): which designs the palette offers.
    const setBox = page.querySelector("[data-tile-set]");
    if (setBox) {
      setBox.addEventListener("picklist:change", (ev) => {
        const id = (ev.detail.values || [])[0];
        if (!id || id === ed.env.tileSet) return;
        ed.env.tileSet = id;
        ed.edit("tile set", (d) => { d.tile_set.id = id; });
        renderDesigns();
      });
    }

    // An undo or redo can bring another tile set back: the pick list and the designs follow the document.
    function syncTileSet() {
      const id = ed.doc.tile_set && ed.doc.tile_set.id;
      if (!setBox || !id || id === ed.env.tileSet) return;
      ed.env.tileSet = id;
      const list = setBox.querySelector("[data-picklist]");
      if (list && list.picklist) list.picklist.set([id]);
    }

    ["change", "tool"].forEach((n) => ed.on(n, (label) => {
      if (n === "change") { if (label === "history") syncTileSet(); render(); }
      sync();
    }));
    render();
    sync();
    return { render };
  }

  E.palette = { mount };
})(this);
