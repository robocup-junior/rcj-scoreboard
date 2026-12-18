/* The judge screen designer page: wires the live preview (RCJJudge.Renderer in design mode), the
 * docked inspector, the Not placed and Checks cards, Undo and Redo, and Save. The draft lives in
 * designer_model.js; the server draws what a draft looks like (`preview`: the bundle, the links an
 * id names, the Checks) and is the judge of what may be saved. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var M, S, view, csrf, url, timer = null, seq = 0, page = "scoring", device = "land", zoom = "fit", saved = null, saving = false;
  var $ = function (id) { return document.getElementById(id); };

  function post(body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    }).then(function (r) { return r.json().then(function (json) { return { ok: r.ok, status: r.status, json: json }; }); });
  }

  // --- drawing ------------------------------------------------------------------------------------

  function rendererSel(sel) {
    return sel && sel.t !== "np" ? { t: sel.t === "add" ? "sec" : sel.t, id: sel.id } : null;
  }

  function renderInspector() {
    var box = $("jd-insp");
    box.innerHTML = '<fieldset class="jd-fields"' + (S.data.readonly ? " disabled" : "") + ">" + D.Inspector.html() + "</fieldset>";
  }

  function renderCards() { $("jd-cards").innerHTML = D.Cards.html(S); }

  function renderToolbar() {
    var undo = M.nextUndo(), redo = M.nextRedo(), dirty = M.dirty(), status;
    $("jd-undo").disabled = !undo;
    $("jd-undo").textContent = undo ? "↶ Undo · " + undo : "↶ Undo";
    $("jd-redo").disabled = !redo;
    $("jd-redo").textContent = redo ? "↷ Redo · " + redo : "↷ Redo";
    $("jd-save").disabled = !dirty || saving;
    if (dirty) status = '<span class="pill warn">Unsaved changes</span>';
    else if (saved) status = '<span class="pill ok">Saved ' + saved.at + (saved.scores ? " · Scores change" : " · No score changes") + "</span>";
    else status = '<span class="pill mute">No changes</span>';
    $("jd-status").innerHTML = status;
    document.querySelectorAll("[data-page]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.page === page)); });
    document.querySelectorAll("[data-device]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.device === device)); });
    document.querySelectorAll("[data-zoom]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.zoom === zoom)); });
  }

  // The height from the top of the preview to the bottom of the window, measured as if the page were
  // not scrolled: Fit then shows the whole device frame without the judge or organizer scrolling.
  function visibleHeight() {
    var box = $("jd-preview").getBoundingClientRect();
    return Math.max(260, window.innerHeight - (box.top + window.scrollY) - 12);
  }

  function refresh() {
    renderInspector();
    renderCards();
    renderToolbar();
    view.setSelection(rendererSel(S.sel));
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

  // --- the server ---------------------------------------------------------------------------------

  function scheduleSync() {
    clearTimeout(timer);
    if (S.data.readonly) return;
    timer = setTimeout(sync, 200);
  }

  function sync() {
    clearTimeout(timer);
    var rev = S.rev, mine = ++seq;
    return post(Object.assign({ action: "preview" }, M.payload())).then(function (r) {
      if (mine !== seq) return;
      if (!r.ok) { S.problem = r.json.error || "The server could not draw this change."; renderCards(); renderToolbar(); return; }
      S.problem = "";
      S.data = Object.assign({}, S.data, r.json);
      var same = JSON.stringify(r.json.bundle.screen) === JSON.stringify(S.layout);
      if (rev === S.rev && !same) { S.layout = JSON.parse(JSON.stringify(r.json.bundle.screen)); }
      r.json.bundle.page = page;
      view.setBundle(r.json.bundle);
      view.setSelection(rendererSel(S.sel));
      renderCards();
      renderToolbar();
      if (rev === S.rev && !same || !$("jd-insp").contains(document.activeElement)) renderInspector();
    }).catch(function () {
      S.problem = "Could not reach the server. Your changes are kept on this page.";
      renderCards();
    });
  }

  function save() {
    if (S.data.readonly || saving) return Promise.resolve();
    saving = true;
    renderToolbar();
    return sync().then(function () {
      if (S.problem) { notice(S.problem, "danger"); return; }
      var snap = M.snapshot();
      return post(Object.assign({ action: "save", tokens: S.tokens }, M.payload())).then(function (r) {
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
        saved = { at: r.json.saved_at, scores: r.json.scores_changed };
        notice("", "info");
        showRescore(r.json.rescore || []);
        renderToolbar();
      });
    }).catch(function () { notice("Could not reach the server. Nothing was saved.", "danger"); }).then(function () { saving = false; renderToolbar(); });
  }

  // --- changes ------------------------------------------------------------------------------------

  function changed(full) {
    view.setScreen(S.layout);
    if (full) renderInspector();
    renderCards();
    renderToolbar();
    view.setSelection(rendererSel(S.sel));
    scheduleSync();
  }

  function setPage(p) {
    page = p;
    view.setPage(p);
    renderToolbar();
  }

  function select(sel, adding) {
    if (sel && sel.t === "add") {
      var s = M.findSection(sel.id, page);
      if (!s) return;
      S.sel = { t: "sec", id: s.id, page: s.page };
      S.adding = { page: s.page, section: s.id, kind: "checkbox", label: "", link: "__pick", error: "" };
    } else {
      S.sel = sel;
      if (!adding) S.adding = null;
      if (sel && sel.t === "sec" && !sel.page) sel.page = page;
    }
    var sel2 = S.sel, owner = sel2 && sel2.t === "el" && M.findEl(sel2.id);
    if (owner && owner.page !== page && owner.page !== "review") setPage(owner.page);
    if (sel2 && sel2.t === "chip" && page !== "scoring") setPage("scoring");
    refresh();
    if (sel2 && window.innerWidth < 1100) $("jd-insp").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function undoRedo(redo) {
    if (S.data.readonly) return;
    if (!(redo ? M.redo() : M.undo())) return;
    view.setScreen(S.layout);
    refresh();
    scheduleSync();
  }

  function onKey(e) {
    if (document.querySelector("dialog[open]")) return;
    var key = e.key.toLowerCase(), mod = e.ctrlKey || e.metaKey;
    if (mod && key === "z" && !e.shiftKey) { e.preventDefault(); undoRedo(false); }
    else if (mod && (key === "y" || (key === "z" && e.shiftKey))) { e.preventDefault(); undoRedo(true); }
    else if (key === "escape" && S.sel) { select(null); }
  }

  function start() {
    var data = JSON.parse($("jd-data").textContent);
    M = D.Model;
    S = M.init(data);
    csrf = data.csrf;
    url = data.urls.data;
    device = window.innerWidth < 700 ? "phone" : "land";
    data.bundle.page = page;
    view = window.RCJJudge.Renderer.create($("jd-preview"), { bundle: data.bundle, mode: "design", device: device, fitHeight: visibleHeight, onSelect: function (sel) { select(sel); } });
    D.Inspector.bind($("jd-insp"), { changed: changed, select: select });
    $("jd-cards").addEventListener("click", function (e) {
      var a = e.target.closest("[data-act]");
      if (a) {
        D.Cards.remember("add", true); // the organizer is building: the Add card stays open
        var id = a.dataset.act === "sec-add" ? M.addSection(a.dataset.p) : M.addChip(a.dataset.k);
        if (a.dataset.act === "sec-add") { setPage(a.dataset.p); S.sel = { t: "sec", id: id, page: a.dataset.p }; } else S.sel = { t: "chip", id: id };
        S.adding = null;
        view.setScreen(S.layout);
        refresh();
        scheduleSync();
        return;
      }
      var b = e.target.closest("[data-sel]");
      if (!b) return;
      var i = b.dataset.sel.indexOf(":");
      select({ t: b.dataset.sel.slice(0, i), id: b.dataset.sel.slice(i + 1) });
    });
    document.querySelectorAll("[data-page]").forEach(function (b) { b.addEventListener("click", function () { setPage(b.dataset.page); }); });
    document.querySelectorAll("[data-zoom]").forEach(function (b) {
      b.addEventListener("click", function () { zoom = b.dataset.zoom; view.setZoom(zoom); renderToolbar(); });
    });
    // Only the organizer's own click on a card's title is remembered: a card drawn open by a redraw is not a choice.
    $("jd-cards").addEventListener("click", function (e) {
      var summary = e.target.closest("summary"), card = summary && summary.parentElement;
      if (card && card.dataset.card) D.Cards.remember(card.dataset.card, !card.open);
    });
    document.querySelectorAll("[data-device]").forEach(function (b) {
      b.addEventListener("click", function () { device = b.dataset.device; view.setDevice(device); renderToolbar(); });
    });
    $("jd-undo").addEventListener("click", function () { undoRedo(false); });
    $("jd-redo").addEventListener("click", function () { undoRedo(true); });
    $("jd-save").addEventListener("click", save);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", function () { view.refit(); });
    window.addEventListener("beforeunload", function (e) { if (M.dirty()) { e.preventDefault(); e.returnValue = ""; } });
    if (data.readonly) document.querySelectorAll("[data-jd-edit]").forEach(function (n) { n.hidden = true; });
    refresh();
    D.App = { select: select, state: function () { return S; } };
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
