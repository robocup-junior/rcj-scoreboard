/* The judge screen designer page: the shell around three tabs (Screen, Blocks, Flow), the top
 * bar (Undo, Redo, Save, the More menu), the Not placed and Checks cards and the talk to the server.
 * The draft and its history live in designer_model.js; the server draws what a draft looks like
 * (`preview`: the bundle, the links an id names, the Checks) and is the judge of what may be saved.
 *
 * Each tab is a module `mount(el, api) -> {render(), destroy(), dataChanged?()}` (D.Grid, D.Blocks,
 * D.FlowTab). It is mounted the first time it opens, drawn again on every change while it is
 * the open one, and given this `api`:
 *   doc()        the screen document (version 3: blocks, groups, flows, layouts), live: change it only inside commit
 *   controls()   the registry of the rule set's Yes/No questions as the draft holds them
 *   data()       what the server sent: bundle, choices, fits, entries, rule_targets, todos, checks...
 *   commit(label, fn, key?)  fn changes doc/controls; one named Undo step (the same key within two
 *                seconds is one step), marks the draft unsaved, draws again, asks the server for a preview
 *   select(sel) / sel()      {t: "blk"|"grp"|"tile"|"chip"|"node"|"np", id}; selecting opens the tab it lives in
 *   newId(prefix), limits(ref), say(text), setTab(name), rev(), readonly(), library()  (library: a site template, no links)
 * `dataChanged()` (optional) is called instead of render() when the server's answer arrives while
 * the organizer is typing in a field of the tab: it must not redraw that field. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var M, S, csrf, url, timer = null, seq = 0, saved = null, saving = false, sayTimer = null;
  var tab = "screen", tabs = {}, facts = null, saveLabel = "";
  var MAP_KEY = "rcj:judge-designer:map:" + location.pathname;
  var $ = function (id) { return document.getElementById(id); };
  var TAB_OF = { tile: "screen", blk: "blocks", grp: "blocks", chip: "blocks", np: "blocks", node: "flow", flow: "flow" };
  var MODULE = { screen: "Grid", blocks: "Blocks", flow: "FlowTab" };

  function post(body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json().then(function (json) { return { ok: r.ok, status: r.status, json: json }; }); });
  }

  // --- the api the tabs get -----------------------------------------------------------------------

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
    limits: function (ref) { return D.Layouts.limits(S.doc, S.data.bundle.tiles, ref); },
    say: say,
    setTab: setTab,
    commit: function (label, fn, key) {
      if (S.data.readonly || !M.commit(label, fn, key)) return false;
      changed();
      return true;
    },
    select: select,
    map: function () { return S.map; },
    // The map the preview is drawn on (stage mode): kept per stage in this browser; resolves when the server has drawn it.
    setMap: function (id) {
      S.map = Number(id);
      try { localStorage.setItem(MAP_KEY, String(id)); } catch (e) { /* the choice just is not remembered */ }
      renderToolbar();
      return sync();
    },
    // Fill a <select> with the stage's maps (or the template sample when it has none).
    fillMaps: fillMaps,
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
    return (S.data.checks || []).filter(function (c) { return c.level === "must"; }).length + (S.problem ? 1 : 0);
  }

  function showProblems() {
    D.Cards.remember("checks", true);
    renderCards();
    var card = document.querySelector("[data-card=checks]");
    if (card) { card.scrollIntoView({ behavior: "smooth", block: "center" }); say(mustCount() + " problem" + (mustCount() === 1 ? "" : "s") + " to fix before saving. They are listed under Checks."); }
  }

  function fillMaps(select) {
    var maps = (S.data.maps || []), sig = JSON.stringify([maps, S.map]);
    if (select.dataset.sig === sig) return;
    select.dataset.sig = sig;
    select.textContent = "";
    (maps.length ? maps : [{ id: "", name: "Template sample" }]).forEach(function (m) {
      var o = document.createElement("option");
      o.value = m.id;
      o.textContent = m.name;
      o.selected = String(m.id) === String(S.map);
      select.appendChild(o);
    });
    select.disabled = !maps.length;
  }

  function renderToolbar() {
    if ($("jd-map")) fillMaps($("jd-map"));
    var undo = M.nextUndo(), redo = M.nextRedo(), dirty = M.dirty(), status;
    $("jd-undo").disabled = !undo;
    $("jd-undo").textContent = undo ? "↶ Undo · " + undo : "↶ Undo";
    $("jd-redo").disabled = !redo;
    $("jd-redo").textContent = redo ? "↷ Redo · " + redo : "↷ Redo";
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
      S.problem = "Could not reach the server. Your changes are kept on this page.";
      renderCards();
    });
  }

  function save() {
    if (S.data.readonly || saving) return Promise.resolve();
    if (mustCount() > 0) { showProblems(); return Promise.resolve(); }
    saving = true;
    renderToolbar();
    return sync().then(function () {
      if (S.problem) { notice(S.problem, "danger"); return; }
      var snap = M.snapshot();
      return post(Object.assign({ action: "save" }, S.mode === "library" ? {} : { tokens: S.tokens }, M.payload())).then(function (r) {
        if (!r.ok) {
          var reload = null;
          if (r.status === 409) {
            reload = document.createElement("a");
            reload.href = window.location.href;
            reload.className = "alert-link ms-2";
            reload.textContent = "Reload";
          }
          notice(r.json.error || "The judge screen could not be saved.", "danger", reload);
          return;
        }
        M.markSaved(r.json.tokens, snap);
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
    if (stored && String(drawn) !== stored && (S.data.maps || []).some(function (m) { return String(m.id) === stored; })) {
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
      var i = b.dataset.sel.indexOf(":");
      select({ t: b.dataset.sel.slice(0, i), id: b.dataset.sel.slice(i + 1) });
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
    if ($("jd-map")) $("jd-map").addEventListener("change", function () { api.setMap($("jd-map").value); });
    document.addEventListener("keydown", onKey);
    window.addEventListener("hashchange", function () { var h = location.hash.slice(1); if (tabs[h] && h !== tab) setTab(h, true); });
    window.addEventListener("beforeunload", function (e) { if (M.dirty()) { e.preventDefault(); e.returnValue = ""; } });
    if (data.readonly) document.querySelectorAll("[data-jd-edit]").forEach(function (n) { n.hidden = true; });
    setTab(tabs[location.hash.slice(1)] ? location.hash.slice(1) : "screen", true);
    renderCards();
    renderToolbar();
    D.App = { select: select, state: function () { return S; }, api: api };
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
