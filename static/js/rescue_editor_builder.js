/*
 * The map builder page: wires the editor core to the page. One code path serves the Maze and the Line
 * page and the public builder (`environment.public`: the map stays in the browser): it takes an
 * `environment` ({league, types, library, palette, ruleSet, inputs, ruleInputs, locked, tileLabels...
 * draftKey}) and a `document` (rcj-rescue-map v2) from
 * two JSON scripts, `#map-document` and `#map-environment`, and knows nothing about where they come
 * from or where a save goes: here the page's form carries the document in `definition_json`.
 *
 * Needs, in this order: rescue_cognitive_rings.js, rescue_map_history.js, rescue_maze_linear.js and
 * rescue_editor_{doc,place,line,route,draw,core,selection}.js, rescue_maze_overlay.js,
 * rescue_editor_{view,tools,keys,inspector,cards,palette,checks,draft}.js (and, for the public builder,
 * rescue_editor_newtype.js and rescue_editor_public.js).
 *
 * Browser: window.RCJEditor.builder.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const P = E.place;

  function json(id) {
    const node = document.getElementById(id);
    return node ? JSON.parse(node.textContent) : null;
  }

  function init(page) {
    const doc = json("map-document");
    const env = json("map-environment");
    const form = page.querySelector("[data-builder-form]");
    const ed = E.create(env, doc);
    const status = page.querySelector("[data-builder-status]");
    const stage = page.querySelector(".med-stage");
    const view = E.view.mount(ed, stage);
    E.tools.attach(ed, view);
    E.keys.attach(ed, view, page);
    E.cards.mount(ed, stage, E.inspector.mount(ed));
    E.palette.mount(ed, page.querySelector(".med-palette"), page);
    E.checks.mount(ed, page);
    ed.view = view;
    root.rcjEditor = ed; // for the page's own scripts and the browser tests

    // --- the status line and the tools -----------------------------------------------------------

    ed.on("say", (text, isError) => {
      status.textContent = text;
      status.classList.toggle("is-danger", isError);
    });

    const toolButtons = page.querySelectorAll("[data-tool]");
    toolButtons.forEach((b) => b.addEventListener("click", () => ed.setTool(b.dataset.tool)));
    function syncTools() {
      toolButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tool === ed.tool)));
      page.querySelectorAll("[data-tool-hint]").forEach((n) => { n.textContent = E.tools.TOOLS[ed.tool].hint; });
    }
    ed.on("tool", syncTools);
    syncTools();

    const undo = page.querySelector("[data-builder-undo]");
    const redo = page.querySelector("[data-builder-redo]");
    function syncHistory() {
      undo.disabled = !ed.history.canUndo();
      redo.disabled = !ed.history.canRedo();
    }
    undo.addEventListener("click", () => ed.undo());
    redo.addEventListener("click", () => ed.redo());
    ["change", "live"].forEach((n) => ed.on(n, syncHistory));
    syncHistory();

    // --- floors and what the map shows -----------------------------------------------------------

    // The numbered floors in one row with "+ floor", and "Remove floor" for the one shown: it takes
    // what is on it along, so a floor with content asks first, naming what goes.
    const floors = page.querySelector("[data-floors]");
    let asking = false;
    const floorText = (text, z) => interpolate(text, { floor: z + 1 }, true);
    function loss() {
      const l = P.floorLoss(ed.doc, ed.floor);
      const parts = [];
      const count = (text, n) => parts.push(interpolate(text, { count: n }, true));
      if (l.tiles) count(ngettext("%(count)s tile with elements", "%(count)s tiles with elements", l.tiles), l.tiles);
      if (l.walls) count(ngettext("%(count)s wall", "%(count)s walls", l.walls), l.walls);
      if (l.placed) count(ngettext("%(count)s placed tile", "%(count)s placed tiles", l.placed), l.placed);
      return parts;
    }
    function renderFloors() {
      floors.replaceChildren();
      const make = (parent, text, attrs, onClick, className) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn btn-sm " + className;
        b.textContent = text;
        Object.keys(attrs).forEach((k) => { if (attrs[k] !== null) b.setAttribute(k, attrs[k]); });
        b.addEventListener("click", onClick);
        parent.appendChild(b);
        return b;
      };
      const row = document.createElement("div");
      row.className = "med-floor-tabs";
      floors.appendChild(row);
      for (let z = 0; z < ed.doc.size.floors; z += 1) {
        const label = floorText(gettext("Floor %(floor)s"), z);
        make(row, String(z + 1), { "data-floor": String(z), "aria-label": label, title: label, "aria-pressed": String(z === ed.floor) }, () => ed.setFloor(z), "med-floor");
      }
      make(row, gettext("+ floor"), { "data-floors-add": "", disabled: ed.locked ? "" : null }, () => ed.edit("floors", (m) => P.addFloor(m)), "med-floor-add");
      if (ed.doc.size.floors < 2) return;
      const remove = () => ed.edit("remove floor", (m) => P.removeFloor(m, ed.floor));
      if (!asking) {
        make(floors, floorText(gettext("Remove floor %(floor)s"), ed.floor), { "data-floors-remove": "", disabled: ed.locked ? "" : null }, () => {
          if (!loss().length) { remove(); return; }
          asking = true;
          renderFloors();
          floors.querySelector("[data-floors-keep]").focus();
        }, "med-floor-remove");
        return;
      }
      const box = document.createElement("div");
      box.className = "med-floor-confirm";
      box.setAttribute("role", "alert");
      box.dataset.floorsAsk = "";
      const say = document.createElement("p");
      say.textContent = interpolate(gettext("Removing floor %(floor)s also removes what is on it: %(contents)s. Undo brings it back."), { floor: ed.floor + 1, contents: loss().join(", ") }, true);
      box.appendChild(say);
      make(box, floorText(gettext("Remove floor %(floor)s"), ed.floor), { "data-floors-confirm": "" }, remove, "btn-danger");
      make(box, gettext("Keep it"), { "data-floors-keep": "" }, () => { asking = false; renderFloors(); }, "");
      box.addEventListener("keydown", (ev) => { if (ev.key === "Escape") { asking = false; renderFloors(); } });
      floors.appendChild(box);
    }
    ["change", "floor"].forEach((n) => ed.on(n, () => { asking = false; renderFloors(); }));
    renderFloors();

    const overlayBox = page.querySelector("[data-overlay-toggle]");
    if (overlayBox) {
      overlayBox.addEventListener("click", () => {
        view.overlay = !view.overlay;
        overlayBox.setAttribute("aria-pressed", String(view.overlay));
        view.render();
      });
    }
    const counts = page.querySelector("[data-overlay-counts]");
    function syncCounts() {
      if (!counts || ed.doc.league !== "maze") return;
      counts.textContent = root.RCJMazeOverlay.summary(ed.derived("maze", (d) => root.RCJMazeOverlay.analyse(d)));
    }
    ["change", "live"].forEach((n) => ed.on(n, syncCounts));
    syncCounts();

    const route = page.querySelector("[data-line-route]");
    function renderRoute() {
      if (!route) return;
      const r = ed.derived("route", (d) => E.route.route(d));
      const end = page.querySelector("[data-line-end]");
      if (end) end.textContent = { goal: gettext("The line reaches the end tile."), zone: gettext("The line ends at the evacuation zone's entrance."), left: gettext("The line is left before the end."), loop: gettext("The route loops."), none: gettext("The start tile has no line yet.") }[r.end];
      route.replaceChildren();
      const dirs = E.route.directions(r.passages);
      r.passages.forEach((p, i) => {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.type = "button";
        b.className = "line-passage";
        const n = document.createElement("span");
        n.className = "line-passage-n";
        n.textContent = String(p.n + 1);
        const text = document.createElement("span");
        const parts = ["(" + (p.tile[0] + 1) + ", " + (p.tile[1] + 1) + ") " + (D.WHERE_NAMES[p.enter] || pgettext("route", "start")) + " → " + (D.WHERE_NAMES[p.exit] || pgettext("route", "end"))];
        if (p.checkpoint) parts.push(pgettext("route", "checkpoint"));
        if (dirs[i]) parts.push(interpolate(pgettext("route", "direction %(number)s"), { number: dirs[i] + 1 }, true));
        text.textContent = parts.join(" · ");
        b.append(n, text);
        b.addEventListener("click", () => {
          ed.setFloor(p.tile[2]);
          ed.select({ kind: "region", z: p.tile[2], x0: p.tile[0], y0: p.tile[1], x1: p.tile[0], y1: p.tile[1] });
        });
        li.appendChild(b);
        route.appendChild(li);
      });
    }
    ["change", "live"].forEach((n) => ed.on(n, renderRoute));
    renderRoute();

    // --- the form: the document goes with it -----------------------------------------------------

    const field = (sel) => form.querySelector(sel);
    const name = field("[name='name']");
    const live = field("[data-map-live-victims]");
    const dead = field("[data-map-dead-victims]");
    const leagueTypes = form.querySelectorAll("[data-map-league-type]");
    const definition = field("[data-map-definition-input]");

    // What the form's own fields say goes into the document before it is posted (they win, as on the server).
    function documentToPost() {
      const d = D.clone(ed.doc);
      d.name = name.value;
      const picked = Array.from(leagueTypes).find((r) => r.checked);
      if (picked) d.league_type = picked.value === "entry" ? "entry" : "standard";
      if (d.league === "line" && live && dead) {
        d.victims = { live: Number(live.value) || 0, dead: Number(dead.value) || 0 };
      }
      return d;
    }

    form.addEventListener("submit", (ev) => {
      if (env.public) { // nothing is posted: the map stays in the browser
        ev.preventDefault();
        return;
      }
      definition.value = JSON.stringify(documentToPost());
      ed.leave();
    });
    leagueTypes.forEach((radio) => radio.addEventListener("change", () => {
      ed.edit("league type", (d) => { d.league_type = radio.value === "entry" ? "entry" : "standard"; });
    }));
    // An undo or redo brings another league type back: the radio shows it, or the save would post the old one.
    ed.on("change", (label) => {
      if (label !== "history") return;
      const radio = Array.from(leagueTypes).find((r) => r.value === (ed.doc.league_type || "standard"));
      if (radio) radio.checked = true;
    });
    // Name and the victims are the form's: they count as unsaved changes too.
    const formState = () => [name.value, live ? live.value : "", dead ? dead.value : ""].join("|");
    let savedForm = formState();
    const baseDirty = ed.dirty.bind(ed);
    const baseSaved = ed.markSaved.bind(ed);
    ed.dirty = () => baseDirty() || formState() !== savedForm;
    ed.markSaved = () => { baseSaved(); savedForm = formState(); };

    // The map on screen with the form's fields in it: what is posted, exported and kept as a draft.
    ed.snapshot = documentToPost;
    // The other way: a whole map came in (an import, a draft, a new map), so the form shows its fields.
    function formFrom(d) {
      name.value = d.name || "";
      const radio = Array.from(leagueTypes).find((r) => r.value === (d.league_type || "standard"));
      if (radio && !radio.checked) radio.click();
      if (d.league === "line" && live && dead) {
        live.value = (d.victims || {}).live || 0;
        dead.value = (d.victims || {}).dead || 0;
      }
    }
    if (env.public) {
      ["restore draft", "import", "new map"].forEach((label) => ed.on("change", (l) => { if (l === label) formFrom(ed.doc); }));
    }

    // The draft banner and the "Restore draft" button need the form's name too: nothing to do here.

    // --- the guide -------------------------------------------------------------------------------

    const guide = page.querySelector("[data-guide]");
    if (guide) {
      const chapters = Array.from(guide.querySelectorAll("[data-chapter]"));
      const links = Array.from(guide.querySelectorAll("[data-go]"));
      const show = (id) => {
        chapters.forEach((c) => { c.hidden = c.dataset.chapter !== id; });
        links.forEach((l) => l.setAttribute("aria-pressed", String(l.dataset.go === id)));
      };
      links.forEach((l) => l.addEventListener("click", () => show(l.dataset.go)));
      page.querySelectorAll("[data-guide-open]").forEach((b) => b.addEventListener("click", () => {
        if (!guide.open) guide.show();
        show(chapters[0].dataset.chapter);
        links[0].focus();
      }));
      guide.querySelector("[data-guide-close]").addEventListener("click", () => guide.close());
      guide.addEventListener("keydown", (ev) => { if (ev.key === "Escape") { ev.preventDefault(); guide.close(); } });
    }

    if (env.public) {
      E.draft.mount(ed, page, env.draftKey, { keep: true });
      E.publicTools.mount(ed, page, env, { blank: D.clone(doc), formFrom });
    } else {
      E.draft.mount(ed, page, env.draftKey || String(doc.name));
    }

    ed.emit("tool");
    return ed;
  }

  E.builder = { init };

  document.addEventListener("DOMContentLoaded", () => {
    const page = document.querySelector("[data-map-builder]");
    if (page) init(page);
  });
})(this);
