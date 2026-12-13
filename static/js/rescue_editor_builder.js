/*
 * The map builder page: wires the editor core to the page. One code path serves the Maze and the Line
 * page and the public builder (`environment.public`: the map stays in the browser): it takes an
 * `environment` ({league, types, library, palette, ruleSet, inputs, ruleInputs, locked, tileSet...,
 * draftKey}) and a `document` (rcj-rescue-map v2) from
 * two JSON scripts, `#map-document` and `#map-environment`, and knows nothing about where they come
 * from or where a save goes: here the page's form carries the document in `definition_json`.
 *
 * Needs, in this order: rescue_cognitive_rings.js, rescue_map_history.js, rescue_maze_linear.js and
 * rescue_editor_{doc,place,line,route,draw,core,selection}.js, rescue_maze_overlay.js,
 * rescue_editor_{view,tools,keys,inspector,palette,checks,draft}.js (and, for the public builder,
 * rescue_editor_newtype.js and rescue_editor_public.js).
 *
 * Browser: window.RCJEditor.builder.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;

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
    E.inspector.mount(ed, page.querySelector("[data-builder-inspector]"));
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

    const floors = page.querySelector("[data-floors]");
    function renderFloors() {
      floors.replaceChildren();
      for (let z = 0; z < ed.doc.size.floors; z += 1) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn btn-sm";
        b.dataset.floor = String(z);
        b.setAttribute("aria-pressed", String(z === ed.floor));
        b.textContent = "Floor " + (z + 1);
        b.addEventListener("click", () => ed.setFloor(z));
        floors.appendChild(b);
      }
    }
    ["change", "floor"].forEach((n) => ed.on(n, renderFloors));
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
      if (end) end.textContent = { goal: "The line reaches the end tile.", zone: "The line ends at the evacuation zone's entrance.", left: "The line is left before the end.", loop: "The route loops.", none: "The start tile has no line yet." }[r.end];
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
        text.textContent = "(" + (p.tile[0] + 1) + ", " + (p.tile[1] + 1) + ") " + (p.enter || "start") + " → " + (p.exit || "end") + (p.checkpoint ? " · checkpoint" : "") + (dirs[i] ? " · direction " + (dirs[i] + 1) : "");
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
    const finished = field("[name='is_finished']");
    const width = field("[data-map-width]");
    const length = field("[data-map-length]");
    const height = field("[data-map-height]");
    const live = field("[data-map-live-victims]");
    const dead = field("[data-map-dead-victims]");
    const leagueTypes = form.querySelectorAll("[data-map-league-type]");
    const definition = field("[data-map-definition-input]");

    function syncSize() {
      width.value = ed.doc.size.width;
      length.value = ed.doc.size.length;
      height.value = ed.doc.size.floors;
    }
    [width, length, height].forEach((n) => { n.readOnly = true; });
    ["change", "live"].forEach((n) => ed.on(n, syncSize));
    syncSize();

    // What the form's own fields say goes into the document before it is posted (they win, as on the server).
    function documentToPost() {
      const d = D.clone(ed.doc);
      d.name = name.value;
      d.finished = !!finished.checked;
      if (d.league === "maze") {
        const picked = Array.from(leagueTypes).find((r) => r.checked);
        if (picked) d.league_type = picked.value === "entry" ? "entry" : "standard";
      } else if (live && dead) {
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
    // Name, finished and the victims are the form's: they count as unsaved changes too.
    const formState = () => [name.value, finished.checked, live ? live.value : "", dead ? dead.value : ""].join("|");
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
      finished.checked = !!d.finished;
      if (d.league === "maze") {
        const radio = Array.from(leagueTypes).find((r) => r.value === (d.league_type || "standard"));
        if (radio && !radio.checked) radio.click();
      } else if (live && dead) {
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
