/* The judge screen designer page: the shell around three tabs (Screen, Blocks, Flow), the top
 * bar (Undo and Redo, the Map and Template pick lists, Save), the Checks card and the talk to the server.
 * The draft and its history live in designer_model.js; the server draws what a draft looks like
 * (`preview`: the bundle, the links an id names, the Checks) and is the judge of what may be saved.
 *
 * Each tab is a module `mount(el, api) -> {render(), destroy(), dataChanged?()}` (D.Grid, D.Blocks,
 * D.FlowTab). It is mounted the first time it opens, drawn again on every change while it is
 * the open one, and given this `api`:
 *   doc()        the screen document (version 3: blocks, groups, flows, layouts), live: change it only inside commit
 *   controls()   the registry of the rule set's Yes/No questions as the draft holds them
 *   data()       what the server sent: bundle, choices, fits, entries, rule_targets, checks...
 *   commit(label, fn, key?)  fn changes doc/controls; one named Undo step (the same key within two
 *                seconds is one step), marks the draft unsaved, draws again, asks the server for a preview
 *   select(sel) / sel()      {t: "blk"|"grp"|"tile"|"node"|"np"|"flow"|"pal", id}; selecting opens the tab it lives in
 *   jump(text)  what a click on a Check does: `text` is the Check's `sel` ("blk:b1#label", "node:run:n3",
 *               "pal:g:sc_last@phone/scoring"...): selects it, opens its tab and shows it (designer_reveal.js)
 *   newId(prefix), limits(ref, width?), say(text), setTab(name), rev(), readonly(), library()  (library: a site template, no links)
 * `dataChanged()` (optional) is called instead of render() when the server's answer arrives while
 * the organizer is typing in a field of the tab: it must not redraw that field. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var M, S, csrf, url, timer = null, seq = 0, saved = null, saving = false, sayTimer = null;
  var tab = "screen", tabs = {}, facts = null, saveLabel = "", plQuiet = false, leaving = false, libraryHome = "", templateTouched = false;
  var MAP_KEY = "rcj:judge-designer:map:" + location.pathname;
  var $ = function (id) { return document.getElementById(id); };
  var TAB_OF = { tile: "screen", pal: "screen", blk: "blocks", grp: "blocks", np: "blocks", node: "flow", flow: "flow" };
  var MODULE = { screen: "Grid", blocks: "Blocks", flow: "FlowTab" };

  function post(body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json().then(function (json) { return { ok: r.ok, status: r.status, json: json }; }); });
  }

  // --- the api the tabs get -----------------------------------------------------------------------

  // A group's tile needs a height that depends on its width: the renderer measures its blocks as the tile draws them.
  // It caches by the screen object, and the draft is edited in place (a commit refits the tiles before it bumps `S.rev`),
  // so it gets a copy of the draft as it reads now (kept while the draft does not change).
  var seen = { json: "", bundle: null, screen: null };
  function measureBundle(doc) {
    var json = JSON.stringify(doc);
    if (seen.json !== json || seen.bundle !== S.data.bundle) seen = { json: json, bundle: S.data.bundle, screen: JSON.parse(json) }; // another map or rule set measures differently
    return Object.assign({}, S.data.bundle, { screen: seen.screen });
  }
  D.Layouts.measure = function (doc, id, w, device) {
    return window.RCJJudge.Renderer.measureGroup(measureBundle(doc), id, w, device);
  };
  // The least width a tile can be drawn at without cutting its content off (the clock: up to the ▶ and the tile's padding).
  D.Layouts.measureMinWidth = function (doc, id, device) {
    return window.RCJJudge.Renderer.measureMinWidth(measureBundle(doc), id, device);
  };

  // What a group's blocks keep per stretch is read off the rules' inputs and the draft's questions.
  // Only the stored questions, as the server reads them: a new one gets its `per` from its group, not the reverse.
  // A library template links nothing, so its blocks are read by id (`byId`).
  D.Flow.entries = function () {
    var controls = {};
    Object.keys(S.stored).forEach(function (id) { controls[id] = { per: S.stored[id] }; });
    return { inputs: S.data.bundle.inputs, controls: controls, byId: S.mode === "library" };
  };

  var api = {
    doc: function () { return S.doc; },
    controls: function () { return S.controls; },
    data: function () { return S.data; },
    rev: function () { return S.rev; },
    readonly: function () { return !!S.data.readonly; },
    library: function () { return S.mode === "library"; },
    facts: function () { return S.facts; },
    sel: function () { return S.sel; },
    newId: function (prefix) { return M.newId(prefix); },
    limits: function (ref, w, device) { return D.Layouts.limits(S.doc, S.data.bundle.tiles, ref, w, device); }, // a group's minimum height depends on its width `w`
    say: say,
    setTab: setTab,
    commit: function (label, fn, key) {
      if (S.data.readonly || !M.commit(label, fn, key)) return false;
      changed();
      return true;
    },
    select: select,
    jump: jump,
    map: function () { return S.map; },
    // The map the preview is drawn on (stage mode): kept per stage in this browser; resolves when the server has drawn it.
    setMap: function (id) {
      S.map = Number(id);
      try { localStorage.setItem(MAP_KEY, String(id)); } catch (e) { /* the choice just is not remembered */ }
      renderToolbar();
      return sync();
    },
  };

  function say(text) {
    var box = $("jd-say");
    box.textContent = text;
    clearTimeout(sayTimer);
    sayTimer = setTimeout(function () { box.textContent = ""; }, 9000);
  }

  // --- drawing ------------------------------------------------------------------------------------

  function renderCards() { $("jd-cards").innerHTML = D.Cards.html(S); }


  // The Must fix the server found (and a refusal of the draft): Save waits until there are none.
  function mustCount() {
    return (S.data.checks || []).filter(function (c) { return c.level === "must"; }).length + D.Layouts.sizeChecks(S.doc, S.data.bundle.tiles).length + (S.problem && !S.offline ? 1 : 0); // a lost connection does not block: Save tries again
  }

  function showProblems() {
    D.Cards.remember("checks", true);
    renderCards();
    var card = document.querySelector("[data-card=checks]");
    if (card) { card.scrollIntoView({ behavior: "smooth", block: "center" }); say(mustCount() + " problem" + (mustCount() === 1 ? "" : "s") + " to fix before saving. They are listed under Checks."); }
  }

  // The Map and Template pick lists (the house widget, one choice each). A change fires picklist:change
  // whoever makes it, so the page's own sets are quiet.
  function plOf(id) {
    var node = $(id);
    if (!node) return null;
    if (!node.picklist && window.RCJPickList) window.RCJPickList.init(node.closest("[data-pl-popover]") || node);
    return node.picklist || null;
  }

  function plShow(id, value) {
    var list = plOf(id);
    if (!list || String(list.values()[0]) === String(value)) return;
    plQuiet = true;
    list.set([String(value)]);
    plQuiet = false;
  }

  function currentTemplate() { return S.mode === "library" ? libraryHome : S.template; }

  function renderToolbar() {
    if ($("jd-map")) plShow("jd-map", S.map);
    if ($("jd-template")) plShow("jd-template", currentTemplate());
    var undo = M.nextUndo(), redo = M.nextRedo(), dirty = M.dirty(), status;
    $("jd-undo").disabled = !undo;
    $("jd-undo").title = (undo ? "Undo: " + undo : "Undo") + " (Ctrl+Z)";
    $("jd-redo").disabled = !redo;
    $("jd-redo").title = (redo ? "Redo: " + redo : "Redo") + " (Ctrl+Y)";
    var update = document.querySelector(".jd-update"); // "Update available" is about the template the screen was saved from
    if (update) update.hidden = templateTouched;
    var must = mustCount();
    $("jd-save").disabled = !dirty || saving;
    $("jd-save").setAttribute("aria-disabled", String(!dirty || saving || must > 0)); // a blocked Save still takes the click: it lists the problems
    $("jd-save").textContent = must > 0 && dirty ? "Fix " + must + " problem" + (must === 1 ? "" : "s") + " to save" : saveLabel;
    if (dirty) status = '<span class="pill warn">Unsaved changes</span>';
    else if (saved && S.mode === "library") status = '<span class="pill ok">Saved ' + saved.at + (saved.cleared ? " · Cleared " + saved.cleared + " link" + (saved.cleared === 1 ? "" : "s") + ": a template links nothing" : "") + "</span>";
    else if (saved) status = '<span class="pill ok">Saved ' + saved.at + (saved.scores ? " · Scores change" : " · No score changes") + "</span>";
    else status = '<span class="pill mute">No changes</span>';
    if (S.data.readonly) status = '<span class="pill mute">Archived: read only</span>';
    $("jd-status").innerHTML = status;
  }

  // --- the Template pick list ----------------------------------------------------------------------

  function pickedLabel(id) {
    var box = document.querySelector("#" + id + " input:checked");
    var row = box && box.closest("[data-pl-row]");
    return row ? row.textContent.replace(/\s+/g, " ").trim() : "";
  }

  // "Save this screen as a new template…" (a tournament's) or "Save as a copy…" (library): asks a name, saves, and the list shows it.
  function saveTemplate() {
    var library = S.mode === "library", league = S.data.bundle.league === "maze" ? "Rescue Maze" : "Rescue Line";
    return window.rcj.dialog.ask({
      title: library ? "Save as a copy" : "Save this screen as a new template",
      body: library
        ? "Makes a new library template from this screen as it is now, saved or not. The template you are editing stays as it was saved."
        : "Saves this screen as it is now as a template of this tournament. Its other " + league + " stages can choose it from the Template list; it never shows in the site library. A template links nothing, so its links are cleared.",
      text: { label: "Template name", value: library ? "Copy of " + (document.querySelector("[data-jd]").dataset.template || "") : "", max: 120 },
      action: "Save template",
    }).then(function (answer) {
      plShow("jd-template", currentTemplate());
      if (!answer.ok) return;
      return post(Object.assign({ action: library ? "copy" : "save_template", name: answer.value }, M.payload())).then(function (r) {
        if (!r.ok) { notice(r.json.error || "The template could not be saved.", "danger"); return; }
        notice("", "info");
        if (library) { leaving = true; window.location.assign(r.json.url); return; }
        plQuiet = true;
        plOf("jd-template").add(r.json.id, r.json.name, "This tournament");
        plQuiet = false;
        plShow("jd-template", currentTemplate());
        say("Saved “" + r.json.name + "” as a template of this tournament. Its other " + league + " stages offer it in their Template list.");
      }).catch(function () { notice("Could not reach the server. The template was not saved.", "danger"); });
    });
  }

  // Another template (or an empty screen): after a confirm, the draft's presentation is replaced as one Undo step; Save writes it and the score rules with it.
  function chooseTemplate(value, name) {
    var others = (S.data.shared_with || []), what = value === "empty" ? "an empty judge screen" : "“" + name + "”";
    window.rcj.dialog.ask({
      title: "Replace this judge screen?",
      body: [
        "Replaces this stage's blocks, groups, arrangement on each page and device, and flows with " + what + ". Blocks and groups come back from the template, linked again by id; what the rules do not have stays Not linked. Your changes to the presentation that you have not saved are replaced too.",
        "Its score actions write through to the score rules" + (others.length ? " and to " + others.join(", ") + ", which score with them" : "") + ". If a stage cannot take them, the Save is refused and nothing changes. Undo takes it back until you save.",
      ],
      action: "Use " + (value === "empty" ? "an empty screen" : name),
    }).then(function (answer) {
      if (!answer.ok) { plShow("jd-template", S.template); return; }
      return post({ action: "template", template: value, layout: S.doc }).then(function (r) {
        if (!r.ok) { plShow("jd-template", S.template); notice(r.json.error || "That template could not be used.", "danger"); return; }
        notice("", "info");
        templateTouched = true;
        api.commit("Use " + (value === "empty" ? "an empty screen" : "template “" + name + "”"), function () {
          S.doc = r.json.layout;
          S.template = value;
          S.sel = null;
        });
        say("Using " + what + ". Save to keep it, or Undo.");
      });
    }).catch(function () { plShow("jd-template", currentTemplate()); notice("Could not reach the server. Nothing was changed.", "danger"); });
  }

  function onTemplatePick() {
    if (plQuiet) return;
    var value = String(plOf("jd-template").values()[0]), now = currentTemplate();
    if (!value || value === now) return;
    if (value === "new" || value === "copy") { saveTemplate(); return; }
    if (S.data.readonly || S.mode === "library") { plShow("jd-template", now); return; }
    chooseTemplate(value, pickedLabel("jd-template"));
  }

  function renderTab(afterServer) {
    var t = tabs[tab], active = document.activeElement, typing;
    if (!t || !t.inst) return;
    typing = afterServer && t.el.contains(active) && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName);
    if (typing) { if (t.inst.dataChanged) t.inst.dataChanged(); }
    else t.inst.render();
  }

  function refresh() {
    if (facts) facts.render();
    renderTab(false);
    renderCards();
    renderToolbar();
  }

  function notice(text, tone, extra) {
    var box = $("jd-notice");
    box.className = "alert alert-" + (tone || "info");
    box.innerHTML = "";
    box.appendChild(document.createTextNode(text));
    if (extra) box.appendChild(extra);
    box.hidden = !text;
    box.setAttribute("role", tone === "danger" ? "alert" : "status");
  }

  function showRescore(steps) {
    var box = $("jd-rescore");
    box.hidden = !steps.length;
    if (!steps.length) return;
    box.innerHTML = "<strong>These rules now score differently.</strong> Runs already scored keep their score until you re-score them. Open the re-score page of each stage:<ul class=\"mb-0\"></ul>";
    steps.forEach(function (s) {
      var li = document.createElement("li"), a = document.createElement("a");
      a.href = s.url;
      a.textContent = s.stale ? "Re-score " + s.stale + " run" + (s.stale === 1 ? "" : "s") + " of " + s.name : "Open the re-score page of " + s.name + " (no run is out of date yet)";
      li.appendChild(a);
      box.querySelector("ul").appendChild(li);
    });
  }

  // --- tabs ---------------------------------------------------------------------------------------

  function setTab(name, quiet) {
    if (!tabs[name]) return;
    tab = name;
    Object.keys(tabs).forEach(function (k) {
      var on = k === name;
      tabs[k].el.hidden = !on;
      tabs[k].button.setAttribute("aria-selected", String(on));
      tabs[k].button.classList.toggle("active", on);
      tabs[k].button.tabIndex = on ? 0 : -1;
    });
    var t = tabs[name], mod = D[MODULE[name]];
    if (!t.inst) {
      if (!mod) { t.el.innerHTML = '<p class="jd-hint">This tab did not load. Reload the page.</p>'; return; }
      t.inst = mod.mount(t.el, api);
    } else t.inst.render();
    placeBar(name);
    if (!quiet) {
      try { history.replaceState(null, "", "#" + name); } catch (e) { /* a frame without history: the tab stays in memory */ }
    }
  }

  // The toolbar (Undo, Redo, status, Save) sits under the tabs, on every tab; on the Screen tab under its Page and Device row.
  function placeBar(name) {
    var bar = $("jd-topbar"), tools = name === "screen" && tabs.screen.el.querySelector(".jd-tools");
    if (tools) tools.after(bar);
    else tabs.screen.el.before(bar);
  }

  // --- the server ---------------------------------------------------------------------------------

  function scheduleSync() {
    clearTimeout(timer);
    if (S.data.readonly) return;
    timer = setTimeout(sync, 200);
  }

  function sync() {
    clearTimeout(timer);
    var rev = S.rev, mine = ++seq;
    return post(Object.assign({ action: "preview" }, M.payload(), S.map ? { map: S.map } : {})).then(function (r) {
      if (mine !== seq) return;
      S.offline = false;
      if (!r.ok) { S.problem = r.json.error || "The server could not draw this change."; renderCards(); renderToolbar(); return; }
      S.problem = "";
      S.data = Object.assign({}, S.data, r.json);
      var same = JSON.stringify(r.json.bundle.screen) === JSON.stringify(S.doc);
      if (rev === S.rev && !same) S.doc = JSON.parse(JSON.stringify(r.json.bundle.screen));
      if (facts) facts.render();
      renderTab(rev === S.rev && same);
      renderCards();
      renderToolbar();
    }).catch(function () {
      if (mine !== seq) return;
      S.offline = true;
      S.problem = "Could not reach the server. Your changes are kept on this page.";
      renderCards();
      renderToolbar();
    });
  }

  function save() {
    if (S.data.readonly || saving) return Promise.resolve();
    // offline, the Checks listed are from before the connection was lost: ask the server first
    if (!S.offline && mustCount() > 0) { showProblems(); return Promise.resolve(); }
    saving = true;
    renderToolbar();
    return sync().then(function () {
      if (S.problem) { notice(S.problem, "danger"); return; }
      if (mustCount() > 0) { showProblems(); return; }
      var snap = M.snapshot();
      return post(Object.assign({ action: "save", tokens: S.tokens }, M.payload())).then(function (r) {
        if (!r.ok) {
          var reload = null;
          if (r.status === 409) {
            reload = document.createElement("a");
            reload.href = window.location.href;
            reload.target = "_blank"; // this tab keeps the unsaved work
            reload.rel = "noopener";
            reload.className = "alert-link ms-2";
            reload.textContent = "Open the newest version in a new tab";
          }
          notice(r.json.error || "The judge screen could not be saved.", "danger", reload);
          return;
        }
        M.markSaved(r.json.tokens, snap);
        ["screen", "rules"].forEach(function (name) { // "Update…" posts what this page last saved
          var field = document.querySelector(".jd-update input[name=token_" + name + "]");
          if (field) field.value = r.json.tokens[name];
        });
        saved = { at: r.json.saved_at, scores: r.json.scores_changed, cleared: r.json.cleared || 0 };
        notice("", "info");
        showRescore(r.json.rescore || []);
        renderToolbar();
      });
    }).catch(function () { notice("Could not reach the server. Nothing was saved.", "danger"); }).then(function () { saving = false; renderToolbar(); });
  }

  // --- changes ------------------------------------------------------------------------------------

  function changed() {
    refresh();
    scheduleSync();
  }

  function select(sel) {
    S.sel = sel;
    var want = sel && TAB_OF[sel.t];
    if (want && want !== tab) setTab(want);
    else renderTab(false);
    renderCards();
  }

  // A click on a Check: go to what it names and show it. `blk:b1#label` is a block's row and its label field.
  function jump(text) {
    var at = text.indexOf("#"), t = D.BlocksUI.selOf(at < 0 ? text : text.slice(0, at));
    select(t);
    D.Reveal.show(t, at < 0 ? "" : text.slice(at + 1));
  }

  function undoRedo(redo) {
    if (S.data.readonly) return;
    var label = redo ? M.redo() : M.undo();
    if (!label) return;
    say((redo ? "Redone: " : "Undone: ") + label + ".");
    refresh();
    scheduleSync();
  }

  function onKey(e) {
    if (document.querySelector("dialog[open], .jd-try")) return;
    var key = e.key.toLowerCase(), mod = e.ctrlKey || e.metaKey;
    if (mod && e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return; // the field's own undo
    if (mod && key === "z" && !e.shiftKey) { e.preventDefault(); undoRedo(false); }
    else if (mod && (key === "y" || (key === "z" && e.shiftKey))) { e.preventDefault(); undoRedo(true); }
    else if (key === "escape" && S.sel) { select(null); }
  }

  function onTabKey(e) {
    var names = Object.keys(tabs), i = names.indexOf(tab), step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    setTab(names[(i + step + names.length) % names.length]);
    tabs[tab].button.focus();
  }

  // The map drawn first is the stage's first; this browser's choice for the stage wins when that map is still there.
  function chooseMap() {
    var drawn = S.data.bundle.map && S.data.bundle.map.id, stored = null;
    S.map = drawn || null;
    try { stored = localStorage.getItem(MAP_KEY); } catch (e) { /* no stored choice */ }
    if (!S.data.readonly && stored && String(drawn) !== stored && (S.data.maps || []).some(function (m) { return String(m.id) === stored; })) {
      S.map = Number(stored);
      scheduleSync();
    }
  }

  function start() {
    var data = JSON.parse($("jd-data").textContent);
    M = D.Model;
    data.template_name = document.querySelector("[data-jd]").dataset.template || "";
    S = M.init(data);
    chooseMap();
    csrf = data.csrf;
    url = data.urls.data;
    document.querySelectorAll("[data-tab]").forEach(function (b) {
      tabs[b.dataset.tab] = { button: b, el: $("jd-panel-" + b.dataset.tab), inst: null };
      b.addEventListener("click", function () { setTab(b.dataset.tab); });
      b.addEventListener("keydown", onTabKey);
    });
    if (S.mode === "library") facts = D.Facts.mount($("jd-facts"), api);
    $("jd-cards").addEventListener("click", function (e) {
      var b = e.target.closest("[data-sel]");
      if (!b) return;
      jump(b.dataset.sel);
    });
    // Only the organizer's own click on a card's title is remembered: a card drawn open by a redraw is not a choice.
    $("jd-cards").addEventListener("click", function (e) {
      var summary = e.target.closest("summary"), card = summary && summary.parentElement;
      if (card && card.dataset.card) D.Cards.remember(card.dataset.card, !card.open);
    });
    $("jd-undo").addEventListener("click", function () { undoRedo(false); });
    $("jd-redo").addEventListener("click", function () { undoRedo(true); });
    saveLabel = $("jd-save").textContent;
    $("jd-save").addEventListener("click", function () { if (!M.dirty()) return; save(); });
    if ($("jd-map")) $("jd-map").addEventListener("picklist:change", function () {
      var id = plOf("jd-map").values()[0];
      if (!plQuiet && id && String(id) !== String(S.map)) api.setMap(id);
    });
    if ($("jd-template")) {
      libraryHome = S.mode === "library" ? String(plOf("jd-template").values()[0]) : "";
      $("jd-template").addEventListener("picklist:change", onTemplatePick);
    }
    document.addEventListener("keydown", onKey);
    window.addEventListener("hashchange", function () { var h = location.hash.slice(1); if (tabs[h] && h !== tab) setTab(h, true); });
    window.addEventListener("beforeunload", function (e) { if (M.dirty() && !leaving) { e.preventDefault(); e.returnValue = ""; } });
    if (data.readonly) document.querySelectorAll("[data-jd-edit]").forEach(function (n) { n.hidden = true; });
    setTab(tabs[location.hash.slice(1)] ? location.hash.slice(1) : "screen", true);
    renderCards();
    renderToolbar();
    D.App = { select: select, state: function () { return S; }, api: api };
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
