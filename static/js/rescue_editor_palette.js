/*
 * The palette: every element type available to the map (its own and the rest of `environment.library`),
 * grouped, as chips to arm (the number keys pick the n-th chip); arming one the map does not hold yet
 * embeds a copy of it (with its source and hash) first. For a Line map also the tile designs, filtered
 * by the "Labels" pick list (it starts on `environment.tileLabels`; a design with none of the ticked
 * labels is left out, and with nothing ticked every design is offered) and by the name typed in the search box. The "Element groups" pick list hides the groups that are not ticked; the hidden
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

  const el = (...a) => root.rcj.el(...a);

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

  function designThumb(design) {
    const svg = S("svg", { viewBox: "0 0 300 300", class: "med-chip-design", "aria-hidden": "true" });
    svg.appendChild(E.draw.design(design));
    S("rect", { width: 300, height: 300, fill: "none", stroke: "#94a3b8", "stroke-width": 6 }, svg);
    return svg;
  }

  function mount(ed, host, page) {
    const where = { wall: gettext("on a tile edge"), corner: gettext("in a corner"), icon: gettext("on a tile"), fill: gettext("paints a tile") };
    // The two groups this site makes up; the others are named in the map.
    const BUILT_IN = "Built in"; // not translated: the name in the map
    const OTHER = "Other"; // not translated: the name in the map
    const ownGroups = { [BUILT_IN]: gettext("Built in"), [OTHER]: gettext("Other") };

    function chip(type, n) {
      const b = el("button", { type: "button", class: "btn med-chip", "data-arm": type.id, "aria-pressed": String(ed.armed === type.id) });
      b.style.setProperty("--swatch", type.colour);
      b.appendChild(swatch(type));
      const label = el("span", { class: "med-chip-label" });
      label.appendChild(el("span", { class: "med-chip-name" }, type.name));
      label.appendChild(el("span", { class: "med-chip-sub muted" }, where[type.placement] + (type.link ? "" : " · " + gettext("map only"))));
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
        const g = t.group || (t.id === D.FLOOR_CHANGE ? BUILT_IN : OTHER);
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
      if (!shown.length) holder.appendChild(el("p", { class: "muted" }, gettext("No group picked.")));
      shown.forEach(([name, list]) => {
        const box = el("div", { class: "med-group", "data-group": name });
        box.appendChild(el("p", { class: "med-group-name" }, Object.hasOwn(ownGroups, name) ? ownGroups[name] : name));
        list.forEach((t) => box.appendChild(chip(t, n++)));
        holder.appendChild(box);
      });
      if (ed.doc.league === "line") renderDesigns();
    }

    const search = host.querySelector("[data-tile-search]");

    function renderDesigns() {
      const designs = host.querySelector("[data-palette-designs]");
      if (!designs) return;
      designs.replaceChildren();
      const palette = ed.env.palette || {};
      const wanted = ed.env.tileLabels || [];
      const labelled = Object.keys(palette).filter((k) => !wanted.length || (palette[k].labels || []).some((l) => wanted.includes(l)));
      const query = search.value.trim().toLowerCase();
      const ids = labelled.filter((k) => (palette[k].name || k).toLowerCase().includes(query));
      if (!labelled.length) designs.appendChild(el("p", { class: "muted" }, ed.env.public ? gettext("No tile has these labels.") : gettext("No tile of this stage has these labels. The Tile set tab copies them from the site library.")));
      else if (!ids.length) designs.appendChild(el("p", { class: "muted" }, gettext("No tile name matches.")));
      else if (query) designs.appendChild(el("p", { class: "muted" }, interpolate(ngettext("%(shown)s of %(count)s tile", "%(shown)s of %(count)s tiles", labelled.length), { shown: ids.length, count: labelled.length }, true)));
      ids.forEach((id, i) => {
        const d = palette[id];
        const b = el("button", { type: "button", class: "btn med-chip med-design-chip", "data-design": id, "aria-pressed": String(ed.armedDesign === id), title: d.name });
        b.appendChild(designThumb(d));
        const label = el("span", { class: "med-chip-label" });
        label.appendChild(el("span", { class: "med-chip-name" }, d.name || id));
        if (d.role && d.role !== "normal") label.appendChild(el("span", { class: "med-chip-sub muted" }, E.inspector.tileRoleName(d.role)));
        b.appendChild(label);
        if (ed.env.notes && ed.env.notes[id]) b.appendChild(el("span", { class: "pill warn", title: ed.env.notes[id].join("; ") }, "!"));
        if (i < 9 && ed.tool === "tile") b.appendChild(el("kbd", {}, String(i + 1)));
        b.addEventListener("click", () => {
          ed.armDesign(id);
          if (ed.env.notes && ed.env.notes[id]) ed.say(ed.env.notes[id].join("; "), true);
        });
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

    if (search) {
      const clear = host.querySelector("[data-tile-search-clear]");
      const changed = () => {
        search.classList.toggle("set", !!search.value);
        clear.hidden = !search.value;
        renderDesigns();
      };
      const empty = () => { search.value = ""; changed(); search.focus(); };
      search.addEventListener("input", changed);
      clear.addEventListener("click", empty);
      search.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") ev.preventDefault(); // it would submit the builder's form
        else if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); empty(); }
      });
    }

    // The label filter (Line): which designs the palette offers. It is not part of the map.
    const labelBox = page.querySelector("[data-tile-labels]");
    if (labelBox) {
      labelBox.addEventListener("picklist:change", (ev) => {
        ed.env.tileLabels = ev.detail.values || [];
        renderDesigns();
      });
    }

    ["change", "tool"].forEach((n) => ed.on(n, (label) => {
      if (n === "change") render();
      sync();
    }));
    render();
    sync();
    return { render };
  }

  E.palette = { mount };
})(this);
