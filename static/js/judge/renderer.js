/*
 * The judge screen drawn from a bundle (rescue.judge.bundle): the Start, Scoring and Review pages of
 * the judge, and the same pages as the designer's live preview. One renderer, three modes. A page is
 * tiles with a free place and size in reference pixels of the device screen, from bundle.screen.layouts[page][device]:
 *
 *   <div class="rj-grid" data-page data-device [data-stacked] style="width:Wpx;height:Hpx">   (position: relative)
 *     <div class="rj-tile" data-ref data-x data-y data-w data-h style="left:..px;top:..px;width:..px;height:..px">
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
 * judge: the device screen at its reference size, scaled uniformly (transform) to the window: the device comes from
 * the window (width < 600 phone, else land when it is as wide as it is high, else port), a tablet fits width and
 * height (never beyond 1.25), a phone fits the width and scrolls; taps go to onAction. design: inside a device
 * frame at the designed size, the tile bodies show sample values and are inert (the designer's overlay takes
 * every pointer and key). try: the frame like design, the page like the judge's, taps change a private sample
 * state (renderer_try.js).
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
  // The judge's device comes from the window, not from the host: a tablet held either way, or a phone.
  const deviceFor = (width, height) => (width < 600 ? "phone" : width >= height ? "land" : "port");
  const windowDevice = () => deviceFor(root.innerWidth, root.innerHeight);
  const MAX_ZOOM = 1.25; // a tablet screen is never enlarged beyond this
  const MIN_ZOOM_BY_HEIGHT = 0.6; // a window that is too low scrolls before the screen gets smaller than this
  const BOTTOM_ROOM = 8; // what the page keeps below the screen, beside its own padding and footer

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
    const cls = kind === "f" ? `rj-tile-fixed rj-t-${t.ref.slice(2)}` : "rj-tile-card";
    return `<div class="rj-tile ${cls}" data-ref="${esc(t.ref)}" data-x="${t.x}" data-y="${t.y}" data-w="${t.w}" data-h="${t.h}" data-name="${esc(meta.name)}" style="left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;--th:${t.h}px"><div class="rj-tile-body">${tileBody(ctx, t.ref)}</div></div>`;
  }

  // The height of a device screen's tile area, px: the designed one (the designer's and Try it's frame, and the Review
  // page's scoring zone, one device screen: D134); on the judge's own page the lowest bottom of a shown tile.
  function gridHeight(ctx, tiles) {
    const grid = ctx.b.tiles.grid;
    if (ctx.frame || ctx.page === "review") return (ctx.page === "review" ? grid.review_height : grid.height)[ctx.device];
    return tiles.reduce((n, t) => Math.max(n, t.y + t.h), 0);
  }

  function gridHtml(ctx) {
    const { stacked, tiles: all } = M.arrangement(ctx.b, ctx.page, ctx.device);
    const tiles = ctx.design ? all : all.filter((t) => onGrid(ctx, t.ref)); // a tile the judge does not see leaves its place free
    return `<div class="rj-grid" data-page="${ctx.page}" data-device="${ctx.device}"${stacked ? ` data-stacked="1"` : ""} style="width:${ctx.b.tiles.grid.width[ctx.device]}px;height:${gridHeight(ctx, tiles)}px">${tiles.map((t) => tileHtml(ctx, t)).join("")}</div>`;
  }

  // The judge's screen: its own box, which the page scales (fitJudge) and under which the Review page's signing starts.
  // In a frame the frame is the screen, so the page's html is left as it is.
  function screenHtml(ctx, html) {
    if (ctx.mode !== "judge") return html;
    const width = ctx.b.tiles.grid.width[ctx.device] + 2 * metric(ctx.b, "screen-side");
    return `<div class="rj-fit"><div class="rj-scr rj-page-${ctx.page}" style="width:${width}px">${html}</div></div>`;
  }

  // The context a tile body is drawn with. `o`: { mode, device, page, state, run, map, nowMs, undoLabel, act }.
  function ctxFor(bundle, o) {
    const design = o.mode === "design";
    const ctx = {
      b: bundle, s: o.state || sampleState(bundle), design, frame: o.mode !== "judge", mode: o.mode,
      library: !!o.library && o.mode !== "judge", ro: o.mode === "judge" && !!(bundle.run && bundle.run.locked), device: o.device, page: o.page,
      act: o.act, map: bundle.map || (o.mode !== "judge" ? J.maps.FAKE : null), run: bundle.run || DEMO,
      nowMs: o.nowMs || (() => Date.now()), undoLabel: o.undoLabel || null, redoLabel: o.redoLabel || null,
      corrected: M.correctedPaths((o.state || {}).events), grid: gridHtml, screen: (html) => screenHtml(ctx, html),
      esc, mmss: U.mmss, btn: U.btn, linkBtn: U.linkBtn, pill: U.pill, head: U.head, runSub: U.runSub, lockedBanner: U.lockedBanner, syncPill: U.syncPill,
    };
    return ctx;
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
        mode, device: framed() ? device : windowDevice(), page, state,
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
        const height = (page === "review" ? bundle.tiles.grid.review_height : bundle.tiles.grid.height)[device];
        rootEl.innerHTML = `<div class="rj rj-${mode}" style="${cssVars(bundle)}"><div class="rj-stage"><div class="rj-dev rj-dev-${device}" style="--gh:${height}px"><div class="rj-scr rj-page-${page}">${html}</div></div></div></div>`;
        fit();
      } else {
        rootEl.innerHTML = `<div class="rj rj-judge" style="${cssVars(bundle)}">${html}</div>`;
        fitJudge();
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

    // The judge's screen at its reference size, scaled uniformly to the window and centred (never non-uniformly, never
    // reflowed by width). A tablet fits the width and the height that is left under the screen's top (the Review page
    // keeps room for its Next: sign button, which is not scaled); a phone fits the width and the page scrolls.
    function fitJudge() {
      const box = rootEl.querySelector(".rj-fit");
      const scr = box && box.firstElementChild;
      if (!box || !scr) return;
      // the width left is the host's, or the window's when a wide page chrome makes the host wider than the window
      const wide = Math.min(rootEl.clientWidth, document.documentElement.clientWidth - box.getBoundingClientRect().left), w = scr.offsetWidth, h = scr.offsetHeight;
      const next = rootEl.querySelector(".rj-next");
      // the room under the screen's top: the window less the Next button (Review), what the page keeps below its content and its footer
      const page = rootEl.closest(".page"), footer = document.querySelector(".site-footer");
      const below = BOTTOM_ROOM + (page ? parseFloat(getComputedStyle(page).paddingBottom) : 0) + (footer ? footer.offsetHeight : 0);
      const left = root.innerHeight - (box.getBoundingClientRect().top + root.scrollY) - (next ? next.offsetHeight : 0) - below;
      const byHeight = windowDevice() === "phone" ? Infinity : Math.max(MIN_ZOOM_BY_HEIGHT, left / h);
      const z = Math.min(wide / w, byHeight, MAX_ZOOM);
      box.style.height = `${Math.ceil(h * z)}px`;
      scr.style.transformOrigin = "0 0";
      const shift = Math.max(0, (wide - w * z) / 2);
      scr.style.transform = `translateX(${shift}px) scale(${z})`;
      const side = (parseFloat(getComputedStyle(scr).paddingLeft) || 0) * z; // the cards below line up with the tiles, not the screen's edge
      rootEl.style.setProperty("--rj-fit-x", `${shift + side}px`);
      scr.style.setProperty("--z", z);
      rootEl.style.setProperty("--rj-fit-w", `${Math.floor(w * z - 2 * side)}px`); // the signing section lines up with the screen above it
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

    rootEl.addEventListener("click", onClick);
    rootEl.addEventListener("keydown", onKey);
    rootEl.addEventListener("input", onInput);
    rootEl.addEventListener("change", onInput);
    function watch() {
      if (observer) observer.disconnect();
      observer = null;
      if (!root.ResizeObserver) return;
      // a frame refits when its host changes size; a judge page redraws when the window crosses a device
      // (window size, orientation) and refits otherwise
      observer = new ResizeObserver(onResize);
      observer.observe(rootEl);
    }
    function onResize() {
      if (framed()) { fit(); return; }
      if (windowDevice() !== sizeWatch) { sizeWatch = windowDevice(); render(); return; }
      fitJudge();
      if (page === "review" && J.resettle) J.resettle(rootEl);
    }
    root.addEventListener("resize", onResize);
    sizeWatch = windowDevice();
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
        root.removeEventListener("resize", onResize);
        if (observer) observer.disconnect();
        rootEl.innerHTML = "";
      },
    };
  }

  // --- measuring a group ---------------------------------------------------------------------------

  // The px height a group's tile needs at tile width `width` (the whole tile: border and padding too): the group's
  // tile body drawn with the tile's own markup and CSS (design mode, as the designer's preview) in a hidden box of that
  // width, so the heading and the wrapping row of blocks lay out exactly as in the tile. The caller snaps it up to the
  // grid. Cached per screen, group, width and device; a screen changed by the designer is a new object.
  const measured = new WeakMap();
  function measureGroup(bundle, groupId, width, device) {
    device = device || "land";
    const key = `${groupId}|${width}|${device}`;
    let cache = measured.get(bundle.screen);
    if (!cache) measured.set(bundle.screen, (cache = new Map()));
    if (cache.has(key)) return cache.get(key);
    const ctx = ctxFor(bundle, { mode: "design", device, page: "scoring" });
    const box = document.createElement("div");
    box.className = "rj rj-design";
    box.style.cssText = `${cssVars(bundle)};position:absolute;left:-10000px;top:0;visibility:hidden;pointer-events:none`;
    box.innerHTML = `<div class="rj-grid" data-page="scoring" data-device="${device}" style="width:${bundle.tiles.grid.width[device]}px"><div class="rj-tile rj-tile-card" style="left:0;top:0;width:${width}px"><div class="rj-tile-body">${J.blocks.groupTile(ctx, groupId)}</div></div></div>`;
    document.body.appendChild(box);
    const height = Math.ceil(box.querySelector(".rj-tile-body").getBoundingClientRect().height);
    box.remove();
    if (!document.fonts || document.fonts.status === "loaded") cache.set(key, height); // a font still loading changes the text
    return height;
  }

  J.Renderer = { create, tileBody, measureGroup };
})(window);
