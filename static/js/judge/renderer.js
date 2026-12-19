/*
 * The judge screen drawn from a bundle (rescue.judge.bundle): the Start, Scoring and Review pages of
 * the judge, and the same pages as the designer's live preview. One renderer, three modes. A page is
 * a grid of tiles, 12 columns, drawn from bundle.screen.layouts[page][device]:
 *
 *   <div class="rj-grid" data-page data-device [data-stacked] style="--cols:12;--rows:N">
 *     <div class="rj-tile" data-ref data-x data-y data-w data-h style="grid-column:..;grid-row:..">
 *       <div class="rj-tile-body">…</div></div> …</div>
 *
 * The page header, the save pill and the banners are not tiles. A tile body comes from
 * RCJJudge.tiles["f:<fixed id>"] (renderer_start / _scoring / _review.js), or renderer_blocks.js for
 * "b:<block id>" and "g:<group id>" (Renderer.tileBody).
 *
 *   const view = RCJJudge.Renderer.create(root, {
 *     bundle,                    // rescue.judge.bundle JSON (+ bundle.run for a judge page)
 *     mode: "judge" | "design" | "try",
 *     device: "land" | "port" | "phone",   // design and try: the frame the page is drawn in
 *     onAction(action),          // judge: { type, ...data } for every tap (see app.js)
 *     nowMs(), undoLabel(), redoLabel(),   // judge: the server's clock; the text of what Undo / Redo would do
 *     fitHeight(),               // design, try: the visible height for the frame
 *     onRender(rootEl),          // after every draw (the designer puts its overlay back)
 *     library,                   // design, try: a template (D109) links nothing, so no "Not linked" notes or marks
 *   });
 *   view.setPage("start" | "scoring" | "review");
 *   view.setScreen(screenV2);       // the designer's changed document
 *   view.setBundle(bundle);         // a whole new bundle (rules or controls changed)
 *   view.setState(state);           // judge: the judge log v2 plus { round, selected_row, floor, sync, score, ui }
 *   view.setDevice(d); view.setMode("design" | "try");
 *   view.setZoom("fit" | "full"); view.refit(); view.gridEl(); view.destroy();
 *
 * judge: draws for the width of the host (>= 940 px land, 600 to 939 port, less phone), rows at least
 * 56 px, taps go to onAction. design: inside a device frame, rows exactly 56 px (so a tile of h rows
 * is h * 56 + (h - 1) * 8 px high), the tile bodies show sample values and are inert (the designer's
 * overlay takes every pointer and key). try: the frame like design, the page like the judge's, taps
 * change a private sample state (renderer_try.js).
 *
 * Needs model.js and renderer_ui.js first. Browser: window.RCJJudge.Renderer.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = J.Model;
  const U = J.util;
  const { esc } = U;

  const DEMO = {
    id: 0, reference: "Run 12", team_name: "Sparks Bergen", team_photo: null, robot_photo: null,
    round: "Round 1", field: "Field 2", scheduled_iso: null, scheduled_label: "10:20", status: "pending",
    locked: false, inspection: { state: "passed", message: "", blocked: false, url: "" },
    draft: {}, signatures: {}, result: null, disputed: false, urls: {}, csrf: "", now_ms: 0,
  };
  // The sizes come from the server (rescue/judge/review_fit.css_vars, in `bundle.tiles.css`): the stylesheet reads them
  // as custom properties of the root, and so do the few places here that do arithmetic with them.
  const metric = (b, name) => parseInt(b.tiles.css[`--rj-${name}`], 10);
  const cssVars = (b) => Object.entries(b.tiles.css).map(([k, v]) => `${k}:${v}`).join(";");
  const naturalWidth = (b, device) => metric(b, `screen-${device}`) + 2 * metric(b, "frame-pad"); // the screen width plus the bezel
  const deviceFor = (width) => (width >= 940 ? "land" : width >= 600 ? "port" : "phone");

  function sampleState(b) {
    const all = M.rounds(b);
    return {
      v: 2, start: { checks: { name: "ok" }, reasons: {} }, clock: {}, inputs: {}, controls: {}, events: [],
      round: all.length ? all[Math.min(1, all.length - 1)].id : null, flow: all.length ? { round: all[Math.min(1, all.length - 1)].id } : {}, selected_row: null, floor: 0, sync: { state: "saved" }, score: {}, ui: {},
    };
  }

  // --- tiles --------------------------------------------------------------------------------------

  // What the designer says about a tile: its name, why it is locked, whether it is a fixed tile.
  function tileMeta(b, ref) {
    const kind = ref.slice(0, 1), id = ref.slice(2);
    if (kind === "f") {
      const f = ((b.tiles || {}).fixed || {})[id] || {};
      return { name: f.name || id, why: f.why || "", locked: true };
    }
    if (kind === "g") return { name: (M.group(b, id) || {}).label || id, why: "", locked: false };
    const el = M.block(b, id);
    return { name: el ? el.label : id, why: "", locked: false };
  }

  function tileBody(ctx, ref) {
    const kind = ref.slice(0, 1), id = ref.slice(2);
    if (kind === "f") return (J.tiles[ref] || (() => ""))(ctx);
    return kind === "g" ? J.blocks.groupTile(ctx, id) : J.blocks.blockTile(ctx, id);
  }

  // Does the judge's grid draw the tile `ref`? A group the Run flow does not show now stays out, and so does a group
  // repeated per tile: its blocks are in the list of the map tile.
  function onGrid(ctx, ref) {
    if (!ref.startsWith("g:")) return true;
    const g = M.group(ctx.b, ref.slice(2));
    if (!g) return true;
    return M.groupShown(ctx.b, ctx.s, g) && J.Flow.repeatOf(ctx.b, g) !== "tile";
  }

  function tileHtml(ctx, t) {
    const kind = t.ref.slice(0, 1);
    if (kind === "g" && !ctx.design && !onGrid(ctx, t.ref)) return ""; // its cells stay free
    const meta = tileMeta(ctx.b, t.ref);
    const th = t.h * metric(ctx.b, "row") + (t.h - 1) * metric(ctx.b, "gap");
    const cls = kind === "f" ? `rj-tile-fixed rj-t-${t.ref.slice(2)}` : "rj-tile-card";
    return `<div class="rj-tile ${cls}" data-ref="${esc(t.ref)}" data-x="${t.x}" data-y="${t.y}" data-w="${t.w}" data-h="${t.h}" data-name="${esc(meta.name)}" style="grid-column:${t.x + 1} / span ${t.w};grid-row:${t.y + 1} / span ${t.h};--th:${th}px"><div class="rj-tile-body">${tileBody(ctx, t.ref)}</div></div>`;
  }

  // On a phone the run controls are a bar that sticks to the foot of the screen. It is placed in the
  // last row of the grid (the rows below it move up), so at the end of the page it covers nothing.
  function dockRunControls(tiles) {
    const bar = tiles.find((t) => t.ref === "f:sc_runctl");
    if (!bar || bar.w !== 12) return tiles;
    const rest = tiles.filter((t) => t !== bar).map((t) => (t.y >= bar.y + bar.h ? { ...t, y: t.y - bar.h } : t));
    return rest.concat({ ...bar, h: 1, y: rest.reduce((n, t) => Math.max(n, t.y + t.h), 0) });
  }

  // The judge sees no empty rows: a row that no shown tile covers is removed and the tiles below move
  // up (x, w and h stay; a tile never shrinks, as every row of its span is covered by itself). The
  // arrangement is the organizer's: a tile keeps its width, except on a phone, where a tile narrower
  // than the screen that was beside a hidden tile (a group shown on the last stretch only) and is
  // now alone in its rows takes the full width, so the hole does not stay.
  function compact(ctx, tiles) {
    const isShown = (t) => onGrid(ctx, t.ref);
    const shown = tiles.filter(isShown);
    const hidden = tiles.filter((t) => !isShown(t));
    const wasBesideHidden = (t) => hidden.some((h) => h.y < t.y + t.h && t.y < h.y + h.h);
    const covered = new Set();
    shown.forEach((t) => { for (let r = t.y; r < t.y + t.h; r++) covered.add(r); });
    const before = (y) => { let n = 0; for (const r of covered) if (r < y) n++; return n; };
    const moved = shown.map((t) => ({ ...t, y: before(t.y), beside: wasBesideHidden(t) }));
    const alone = (t) => moved.every((o) => o === t || o.y >= t.y + t.h || t.y >= o.y + o.h);
    return moved.map((m) => {
      const { beside, ...t } = m;
      return ctx.device === "phone" && t.w < 12 && beside && alone(m) ? { ...t, x: 0, w: 12 } : t;
    });
  }

  // The rows of a device screen's grid: the designed number in a frame (the designer's and Try it's), as many as the
  // shown tiles need on the judge's own page. The Review page's scoring zone is one device screen (D134): its own number.
  function gridRows(b, page, device) {
    const grid = (b.tiles || {}).grid || { rows: { land: 12, port: 18, phone: 28 }, review_rows: { land: 8, port: 14, phone: 28 } };
    return (page === "review" ? grid.review_rows : grid.rows)[device];
  }

  function gridHtml(ctx) {
    const arr = M.arrangement(ctx.b, ctx.page, ctx.device);
    const { stacked } = arr;
    let tiles = arr.tiles;
    if (ctx.mode === "judge") tiles = compact(ctx, ctx.device === "phone" ? dockRunControls(tiles) : tiles);
    const rows = ctx.frame ? gridRows(ctx.b, ctx.page, ctx.device) : tiles.reduce((n, t) => Math.max(n, t.y + t.h), 0);
    return `<div class="rj-grid" data-page="${ctx.page}" data-device="${ctx.device}"${stacked ? ` data-stacked="1"` : ""} style="--cols:12;--rows:${rows}">${tiles.map((t) => tileHtml(ctx, t)).join("")}</div>`;
  }

  // The context a tile body is drawn with. `o`: { mode, device, page, state, run, map, nowMs, undoLabel, act }.
  function ctxFor(bundle, o) {
    const design = o.mode === "design";
    return {
      b: bundle, s: o.state || sampleState(bundle), design, frame: o.mode !== "judge", mode: o.mode,
      library: !!o.library && o.mode !== "judge", ro: o.mode === "judge" && !!(bundle.run && bundle.run.locked), device: o.device, page: o.page,
      act: o.act, map: bundle.map || (o.mode !== "judge" ? J.maps.FAKE : null), run: bundle.run || DEMO,
      nowMs: o.nowMs || (() => Date.now()), undoLabel: o.undoLabel || null, redoLabel: o.redoLabel || null,
      corrected: M.correctedPaths((o.state || {}).events), grid: gridHtml,
      esc, mmss: U.mmss, btn: U.btn, linkBtn: U.linkBtn, pill: U.pill, head: U.head, runSub: U.runSub, lockedBanner: U.lockedBanner, syncPill: U.syncPill,
    };
  }

  // --- create -------------------------------------------------------------------------------------

  function create(rootEl, opts) {
    let bundle = opts.bundle;
    let mode = opts.mode || "judge";
    let device = opts.device || "land";
    let zoom = "fit";
    let page = bundle.page || "start";
    let state = null;
    let observer = null, sizeWatch = null;
    let nextFocus = null, lastSel = null;
    let tryer = null;

    const framed = () => mode !== "judge";
    function resetState() {
      if (mode === "judge") state = { start: { checks: {} }, clock: {}, inputs: {}, controls: {}, events: [], ui: {}, ...(opts.state || {}) };
      else {
        state = sampleState(bundle);
        tryer = mode === "try" ? J.Try.create({ bundle: () => bundle, state: () => state, page: () => page, redraw: () => render() }) : null;
      }
    }
    resetState();

    const focusKey = (n) => n.dataset.fk || (n.dataset.a ? ["a", n.dataset.a, n.dataset.id, n.dataset.op, n.dataset.k, n.dataset.i, n.dataset.chip, n.dataset.key, n.dataset.d, n.dataset.v, n.dataset.tile, n.dataset.slot].join("|") : n.dataset.in ? "in|" + n.dataset.in : "");

    function ctx() {
      return ctxFor(bundle, {
        mode, device: framed() ? device : deviceFor(rootEl.clientWidth), page, state,
        library: !!opts.library, nowMs: opts.nowMs, undoLabel: mode === "try" ? tryer.undoLabel() : opts.undoLabel ? opts.undoLabel() : null,
        redoLabel: mode === "try" ? tryer.redoLabel() : opts.redoLabel ? opts.redoLabel() : null,
        act: dispatch,
      });
    }

    function dispatch(a) {
      if (mode === "judge") { if (opts.onAction) opts.onAction(a); } else if (tryer) tryer.handle(a);
    }

    function render() {
      const active = rootEl.contains(document.activeElement) ? document.activeElement : null;
      const key = nextFocus || (active ? focusKey(active) : "");
      nextFocus = null;
      const caret = active && "selectionStart" in active && active.tagName !== "BUTTON" ? [active.selectionStart, active.selectionEnd] : null;
      const y = window.scrollY;
      const inner = [...rootEl.querySelectorAll(".rj-tile[data-ref] > .rj-tile-body")].map((b) => [b.parentNode.dataset.ref, b.scrollTop]).filter((x) => x[1]);
      const picture = rootEl.querySelector(".rj-img"); // kept, so the map does not blink at every tap
      const c = ctx();
      const draw = J.pages[page];
      const html = draw ? draw(c) : "";
      if (framed()) {
        rootEl.innerHTML = `<div class="rj rj-${mode}" style="${cssVars(bundle)}"><div class="rj-stage"><div class="rj-dev rj-dev-${device}" style="--rows:${gridRows(bundle, page, device)}"><div class="rj-scr rj-page-${page}">${html}</div></div></div></div>`;
        fit();
      } else {
        rootEl.innerHTML = `<div class="rj rj-judge" style="${cssVars(bundle)}"><div class="rj-scr rj-page-${page}">${html}</div></div>`;
      }
      const fresh = rootEl.querySelector(".rj-img");
      if (picture && fresh && picture.src === fresh.src) fresh.replaceWith(picture);
      // a list that scrolls inside its tile keeps its place across a redraw (before the Review page measures it: the "Scroll for more" hint must know where the list stands)
      inner.forEach(([ref, top]) => { const t = [...rootEl.querySelectorAll(".rj-tile[data-ref]")].find((n) => n.dataset.ref === ref); if (t) t.firstElementChild.scrollTop = top; });
      if (J.afterRender) J.afterRender(rootEl, c);
      let found = null;
      if (key) {
        found = [...rootEl.querySelectorAll("[data-a],[data-in]")].find((n) => focusKey(n) === key && !n.disabled);
        if (found) {
          found.focus({ preventScroll: true });
          if (caret) try { found.setSelectionRange(caret[0], caret[1]); } catch (e) { /* not a text field */ }
        }
      }
      // A tile that has just opened its list takes the focus into it (Esc brings it back, see onKey).
      const sel = state.selected_row || null;
      if (sel && sel !== lastSel) {
        const first = rootEl.querySelector('.rj-tilepop [data-a]:not([disabled]):not([data-a="select-tile"])') || rootEl.querySelector(".rj-tilepop [data-a]");
        if (first) first.focus({ preventScroll: true });
      }
      lastSel = sel;
      if (!framed()) window.scrollTo(0, y);
      if (opts.onRender) opts.onRender(rootEl);
    }

    function fit() {
      const dev = rootEl.querySelector(".rj-dev");
      const stage = rootEl.querySelector(".rj-stage");
      if (!dev || !stage) return;
      const full = zoom === "full";
      // Fit shows the whole frame, width and height, never larger than real size; the host says how
      // tall the visible area is (opts.fitHeight), without it only the width limits.
      const room = !full && opts.fitHeight ? opts.fitHeight() : null;
      const byHeight = room ? Math.max(0, room - 28) / dev.offsetHeight : Infinity;
      const z = full ? 1 : Math.min(1, Math.max(0.2, Math.min((rootEl.clientWidth - 8) / naturalWidth(bundle, device), byHeight)));
      // Fit centres the frame; the real size starts at the left and scrolls sideways.
      dev.style.left = full ? "0" : "";
      dev.style.transformOrigin = full ? "top left" : "";
      dev.style.transform = full ? "none" : `translateX(-50%) scale(${z})`;
      dev.style.setProperty("--z", z);
      stage.style.overflowX = full ? "auto" : "";
      stage.style.height = `${dev.offsetHeight * z + 28}px`;
    }

    // Next: sign scrolls to the signing section (or the way back); focus follows so a keyboard user lands in it.
    function scrollZone(sel) {
      const zone = rootEl.querySelector(sel);
      if (!zone) return;
      const calm = root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches;
      zone.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
      zone.focus({ preventScroll: true });
    }

    function onClick(e) {
      if (mode === "design") return;
      const n = e.target.closest("[data-a]");
      if (!n) {
        // a tap anywhere else closes the list of a map tile
        if (state.selected_row && !e.target.closest(".rj-tilepop")) dispatch({ type: "select-tile", id: "" });
        return;
      }
      if (n.disabled) return;
      if (n.dataset.a === "sign-next" || n.dataset.a === "sign-prev") { scrollZone(n.dataset.a === "sign-next" ? ".rj-zone-sign" : ".rj-zone-score"); return; }
      if (state.selected_row && n.dataset.a !== "tile" && !n.closest(".rj-tilepop")) dispatch({ type: "select-tile", id: "" });
      const { a, ...data } = n.dataset;
      dispatch({ type: a, ...data });
    }
    function onKey(e) {
      if (mode === "design" || e.key !== "Escape" || !state.selected_row) return;
      const tile = rootEl.querySelector('[data-a="tile"][aria-expanded="true"]');
      if (tile) nextFocus = focusKey(tile);
      e.preventDefault();
      dispatch({ type: "select-tile", id: "" });
    }
    function onInput(e) {
      const n = e.target.closest("[data-in]");
      if (!n || mode !== "judge" || !opts.onAction) return;
      opts.onAction({ type: "input", key: n.dataset.in, value: n.type === "checkbox" ? n.checked : n.value, kind: e.type });
    }

    rootEl.addEventListener("toggle", () => { if (page === "review" && J.resettle) J.resettle(rootEl); }, true); // "Every step of the rules" opens
    rootEl.addEventListener("click", onClick);
    rootEl.addEventListener("keydown", onKey);
    rootEl.addEventListener("input", onInput);
    rootEl.addEventListener("change", onInput);
    function watch() {
      if (observer) observer.disconnect();
      observer = null;
      if (!root.ResizeObserver) return;
      // a frame refits when its host changes size; a judge page redraws when its width crosses a device size
      observer = new ResizeObserver(() => {
        if (framed()) fit();
        else if (deviceFor(rootEl.clientWidth) !== sizeWatch) { sizeWatch = deviceFor(rootEl.clientWidth); render(); }
        else if (page === "review" && J.resettle) J.resettle(rootEl);
      });
      observer.observe(rootEl);
    }
    sizeWatch = deviceFor(rootEl.clientWidth);
    watch();
    render();

    return {
      root: rootEl,
      setPage(p) { page = p; render(); },
      setScreen(screen) { bundle = { ...bundle, screen }; render(); },
      setBundle(b) { bundle = b; if (framed()) resetState(); render(); },
      setState(s) { if (mode === "judge") state = s; render(); },
      setDevice(d) { device = d; render(); },
      setMode(m) { mode = m; resetState(); watch(); render(); },
      setZoom(z) { zoom = z; render(); },
      refit() { if (framed()) fit(); },
      gridEl() { return rootEl.querySelector(".rj-grid"); },
      get page() { return page; },
      destroy() {
        rootEl.removeEventListener("click", onClick);
        rootEl.removeEventListener("keydown", onKey);
        rootEl.removeEventListener("input", onInput);
        rootEl.removeEventListener("change", onInput);
        if (observer) observer.disconnect();
        rootEl.innerHTML = "";
      },
    };
  }

  J.Renderer = { create, tileBody };
})(window);
