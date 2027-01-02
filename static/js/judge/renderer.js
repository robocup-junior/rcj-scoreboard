/*
 * The judge screen drawn from a bundle (rescue.judge.bundle): the Start, Scoring and Review pages of
 * the judge, and the same pages as the designer's live preview. One renderer, three modes. A page is
 * tiles with a free place and size in reference pixels of the device screen, from bundle.screen.layouts[page][device]:
 *
 *   <div class="rj-grid" data-page data-device [data-stacked] [data-fit | data-flow=refWidth] style="...">   (position: relative)
 *     <div class="rj-tile" data-ref data-x data-y data-w data-h style="left:..;top:..;width:..;height|min-height:..">
 *       <div class="rj-tile-body">…</div></div> …</div>
 *
 * The edit view (design) puts every tile at its stored px, exactly. The judge page and Try it flow: x and w are
 * proportions of the grid's width, y and h scale by (grid width / reference width), the content inside a tile is
 * normal CSS at its normal size, and a tile whose content needs more than its height grows and pushes the tiles
 * below it down (flowGrid). Nothing is clipped, scaled down or overlapped.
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
 * Try it: view.setSize({ w, h }) shows the page in a window of that size (none: the device's designed size), laid out as
 * the judge's page is, and the whole frame is scaled to fit the host.
 *
 * judge: the device screen as wide as the window (at most 1.25 x its reference width, centred). The device comes from the
 * window (width < 600 or height < 500 phone, else land when it is as wide as it is high, else port); taps go to onAction.
 * A tablet's page is one window: every tile keeps its share of the tile area in both directions, nothing grows or moves,
 * and a tile whose content needs more room shows it smaller. A phone's tiles are stacked: a tile grows to hold its
 * content, pushes the ones below down, and the page scrolls. design: inside a device frame at the designed size,
 * the tile bodies show their real content with sample values and are inert (the designer's overlay takes every
 * pointer and key). try: the frame like design (a fixed frame at the reference width, so the flow is at scale 1), the
 * page like the judge's, taps and signatures change a private sample state (renderer_try.js).
 * Review's two zones take turns in Try it's window, the signing section scaled to fit a tablet's.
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
  // What the page keeps besides the head, the screen's padding and its tiles: the banner slot of Scoring, the Next button of Review.
  const PAGE_EXTRA = { scoring: 52, review: 60 };
  // The judge's device comes from the window, not from the host: a tablet held either way, or a phone held either way
  // (a phone turned sideways is wide, but too low for a tablet's one window).
  const deviceFor = (width, height) => (width < 600 || height < 500 ? "phone" : width >= height ? "land" : "port");
  const windowDevice = () => deviceFor(root.innerWidth, root.innerHeight);
  const MAX_SCALE = 1.25; // the judge's screen is never wider than this times its reference width
  const pct = (v) => Math.round(v * 1e6) / 1e4; // a fraction as a percentage, 4 decimals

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
    if (ref.startsWith("f:st_")) return !!tileBody(ctx, ref); // a photo or inspection this league has not
    if (!ref.startsWith("g:")) return true;
    const g = M.group(ctx.b, ref.slice(2));
    if (!g) return true;
    return M.groupShown(ctx.b, ctx.s, g) && J.Flow.repeatOf(ctx.b, g) !== "tile";
  }

  function tileHtml(ctx, t, high) {
    const kind = t.ref.slice(0, 1);
    if (kind === "g" && !ctx.design && !onGrid(ctx, t.ref)) return ""; // its cells stay free
    const meta = tileMeta(ctx.b, t.ref);
    const cls = kind === "f" ? `rj-tile-fixed rj-t-${t.ref.slice(2)}` : "rj-tile-card";
    // the edit view keeps the stored px; a tablet's page gives all four as proportions of the tile area (`high` px in the
    // reference screen); a phone's gives x and w so, and flowGrid sets the top and the least height
    const ref = ctx.b.tiles.grid.width[ctx.device];
    const place = ctx.design
      ? `left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px`
      : ctx.device === "phone"
        ? `left:${pct(t.x / ref)}%;top:${t.y}px;width:${pct(t.w / ref)}%;min-height:${t.h}px`
        : `left:${pct(t.x / ref)}%;top:${pct(t.y / high)}%;width:${pct(t.w / ref)}%;height:${pct(t.h / high)}%`;
    return `<div class="rj-tile ${cls}" data-ref="${esc(t.ref)}" data-x="${t.x}" data-y="${t.y}" data-w="${t.w}" data-h="${t.h}" data-name="${esc(meta.name)}" style="${place};--th:${t.h}px"><div class="rj-tile-body">${tileBody(ctx, t.ref)}</div></div>`;
  }

  // The designed height of a device screen's tile area, px.
  const areaHeight = (b, page, device) => (page === "review" ? b.tiles.grid.review_height : b.tiles.grid.height)[device];

  function gridHtml(ctx) {
    const { stacked, tiles: all } = M.arrangement(ctx.b, ctx.page, ctx.device);
    const tiles = ctx.design ? all : all.filter((t) => onGrid(ctx, t.ref)); // a tile the judge does not see leaves its place free
    const ref = ctx.b.tiles.grid.width[ctx.device];
    const lowest = tiles.reduce((n, t) => Math.max(n, t.y + t.h), 0);
    // a tablet with no arrangement of its own stacks the landscape tiles, which can end below the designed area
    const high = Math.max(areaHeight(ctx.b, ctx.page, ctx.device), lowest);
    const how = ctx.design ? "" : ctx.device === "phone" ? ` data-flow="${ref}"` : ` data-fit="1"`;
    const size = ctx.design ? `width:${ref}px;height:${areaHeight(ctx.b, ctx.page, ctx.device)}px` : ctx.device === "phone" ? `height:${lowest}px` : "";
    return `<div class="rj-grid" data-page="${ctx.page}" data-device="${ctx.device}"${stacked ? ` data-stacked="1"` : ""}${how} style="${size}">${tiles.map((t) => tileHtml(ctx, t, high)).join("")}</div>`;
  }

  // The judge's screen: its own box (as wide as the window up to the cap, see rescue-judge.css), above the Review page's signing.
  // Try it's frame is a window of its own size, so it draws the same. The edit view's frame is the screen, so its html is left as it is.
  function screenHtml(ctx, html) {
    return ctx.mode === "design" ? html : `<div class="rj-scr rj-page-${ctx.page}">${html}</div>`;
  }

  // The window Try it shows a device's page in unless another size is picked: the device's screen width, and as tall as
  // the tile area plus what the page keeps besides its tiles.
  function designedSize(bundle, page, device) {
    const h = areaHeight(bundle, page, device) + metric(bundle, "chrome") + (PAGE_EXTRA[page] || 0);
    return { w: metric(bundle, `screen-${device}`), h };
  }

  // A tablet's tile keeps its rectangle. Content that needs more room than that is laid out in a bigger box and scaled
  // back down into the tile, at the largest scale at which it all fits (it reflows at each, so found by halving). First
  // the controls keep their touch size (--rj-target, the stylesheet's) while the rest shrinks; only a tile that cannot
  // hold them so at HOLD or more scales everything alike, down to LEAST (content that does not fit even so sticks out).
  const HOLD = 0.6, LEAST = 0.2;
  function fitTile(tile) {
    const body = tile.firstElementChild;
    const size = (s, held) => {
      body.style.cssText = s < 1 ? `flex:none;width:${100 / s}%;height:${100 / s}%;transform:scale(${s});transform-origin:0 0;--rj-target:${44 / s}px` : "";
      body.toggleAttribute("data-held", held && s < 1);
    };
    const fits = () => body.scrollHeight <= body.clientHeight && body.scrollWidth <= body.clientWidth;
    size(1, false);
    if (fits()) return;
    size(HOLD, true);
    const held = fits();
    let low = held ? HOLD : LEAST, high = 1;
    for (let i = 0; i < 7; i++) {
      const mid = (low + high) / 2;
      size(mid, held);
      if (fits()) low = mid; else high = mid;
    }
    size(low, held);
  }

  // Lays out a flowing grid at its width: x and w are already proportions of it; y, h and the content's room scale by
  // k = width / reference width. Every tile is at least its scaled height and as tall as its content when that is more;
  // a tile that starts below another in the reference screen and shares columns with it never starts above the other's
  // bottom (plus the reference gap, scaled), so a taller tile pushes the ones under it down and tiles never overlap.
  // Tiles side by side keep their top, and the tiles of one column keep their left edge.
  function flowGrid(grid) {
    const width = grid.clientWidth;
    if (!width) return;
    const k = width / Number(grid.dataset.flow);
    const seen = grid.getBoundingClientRect().width / width || 1; // a frame scaled by transform measures bigger or smaller than it lays out
    const tiles = [...grid.children].filter((n) => n.classList.contains("rj-tile"))
      .map((el) => ({ el, x: +el.dataset.x, y: +el.dataset.y, w: +el.dataset.w, h: +el.dataset.h }))
      .sort((p, q) => p.y - q.y || p.x - q.x);
    const put = (el, prop, value) => { if (el.style.getPropertyValue(prop) !== value) el.style.setProperty(prop, value); };
    tiles.forEach((p) => { put(p.el, "min-height", `${p.h * k}px`); put(p.el, "--th", `${p.h * k}px`); });
    tiles.forEach((p) => { p.height = p.el.getBoundingClientRect().height / seen; });
    let end = 0;
    tiles.forEach((p, i) => {
      let top = p.y * k;
      for (let j = 0; j < i; j++) {
        const q = tiles[j];
        if (q.x < p.x + p.w && p.x < q.x + q.w) top = Math.max(top, q.top + q.height + Math.max(0, p.y - q.y - q.h) * k);
      }
      p.top = top;
      put(p.el, "top", `${top}px`);
      end = Math.max(end, top + p.height);
    });
    put(grid, "height", `${end}px`);
  }

  // The context a tile body is drawn with. `o`: { mode, device, page, state, run, map, nowMs, undoLabel, act }.
  function ctxFor(bundle, o) {
    const design = o.mode === "design";
    const ctx = {
      b: bundle, s: o.state || sampleState(bundle), design, frame: o.mode !== "judge", mode: o.mode,
      library: !!o.library && o.mode !== "judge", ro: o.mode === "judge" && !!(bundle.run && bundle.run.locked), device: o.device, page: o.page,
      act: o.act, shown: o.shown || {}, map: bundle.map || (o.mode !== "judge" ? J.maps.FAKE : null), run: o.state && o.state.submitted ? { ...DEMO, locked: true } : bundle.run || DEMO,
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
    let size = opts.size || null; // try: the window the frame shows, { w, h } px; none: the device's designed size
    let zoom = "fit";
    let page = bundle.page || "start";
    let state = null;
    let observer = null, tileObserver = null, queued = 0, sizeWatch = null;
    let nextFocus = null, lastSel = null;
    let tryer = null;

    const framed = () => mode !== "judge";
    // try: the window the frame shows and the device its width asks for (as the judge's page does for the real window)
    function viewport() {
      return size ? { ...size, device: deviceFor(size.w, size.h) } : { ...designedSize(bundle, page, device), device };
    }
    const deviceNow = () => (mode === "try" ? viewport().device : framed() ? device : windowDevice());
    function resetState() {
      if (mode === "judge") state = { start: { checks: {} }, clock: {}, inputs: {}, controls: {}, events: [], ui: {}, ...(opts.state || {}) };
      else {
        state = sampleState(bundle);
        tryer = mode === "try" ? J.Try.create({ bundle: () => bundle, state: () => state, page: () => page, redraw: () => render() }) : null;
      }
    }
    resetState();

    const focusKey = (n) => n.dataset.fk || (n.dataset.a ? ["a", n.dataset.a, n.dataset.id, n.dataset.op, n.dataset.k, n.dataset.i, n.dataset.key, n.dataset.d, n.dataset.v, n.dataset.tile, n.dataset.slot].join("|") : n.dataset.in ? "in|" + n.dataset.in : "");

    function ctx() {
      return ctxFor(bundle, {
        mode, device: deviceNow(), page, state,
        library: !!opts.library, nowMs: opts.nowMs, undoLabel: mode === "try" ? tryer.undoLabel() : opts.undoLabel ? opts.undoLabel() : null,
        redoLabel: mode === "try" ? tryer.redoLabel() : opts.redoLabel ? opts.redoLabel() : null,
        act: dispatch, shown: opts.shown ? opts.shown() : null,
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
      // A tile's list and Try it's phone window scroll by themselves and are drawn anew: keep their place.
      const scrolled = [...rootEl.querySelectorAll(".rj-tilepop, .rj-viewport")].map((n) => [n.dataset.tile ? `.rj-tilepop[data-tile="${n.dataset.tile}"]` : `.rj-viewport[data-zone="${n.dataset.zone}"]`, n.scrollTop]);
      const c = ctx();
      const draw = J.pages[page];
      const html = draw ? draw(c) : "";
      if (mode === "try") {
        const v = viewport();
        const cap = Math.round(MAX_SCALE * bundle.tiles.grid.width[v.device] + 2 * metric(bundle, "screen-side"));
        rootEl.innerHTML = `<div class="rj rj-try"${v.device === "phone" ? "" : ` data-fit="1"`} style="${cssVars(bundle)};--rj-max-w:${cap}px"><div class="rj-stage"><div class="rj-dev rj-dev-${v.device}" style="width:${v.w + 2 * metric(bundle, "frame-pad")}px"><div class="rj-viewport" data-zone="${state.zone || "score"}" style="width:${v.w}px;height:${v.h}px">${html}</div></div></div></div>`;
        fit();
      } else if (framed()) {
        const height = (page === "review" ? bundle.tiles.grid.review_height : bundle.tiles.grid.height)[device];
        rootEl.innerHTML = `<div class="rj rj-${mode}" style="${cssVars(bundle)}"><div class="rj-stage"><div class="rj-dev rj-dev-${device}" style="--gh:${height}px"><div class="rj-scr rj-page-${page}">${html}</div></div></div></div>`;
        fit();
      } else {
        // The new screen is short until it is laid out: hold the height, or the browser clamps the scroll.
        rootEl.style.minHeight = `${rootEl.offsetHeight}px`;
        const cap = Math.round(MAX_SCALE * bundle.tiles.grid.width[windowDevice()] + 2 * metric(bundle, "screen-side"));
        rootEl.innerHTML = `<div class="rj rj-judge"${windowDevice() === "phone" ? "" : ` data-fit="1"`} style="${cssVars(bundle)};--rj-max-w:${cap}px">${html}</div>`;
      }
      layout();
      if (J.afterRender) J.afterRender(rootEl, c);
      scrolled.forEach(([sel, top]) => { const n = top && rootEl.querySelector(sel); if (n) n.scrollTop = top; });
      if (key) {
        const found = [...rootEl.querySelectorAll("[data-a],[data-in]")].find((n) => focusKey(n) === key && !n.disabled);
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
      if (!framed()) {
        rootEl.style.minHeight = "";
        // "instant": the page's own scroll-behavior is smooth, which would show the way back
        if (window.scrollY !== y) window.scrollTo({ top: y, behavior: "instant" });
      }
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
      const z = full ? 1 : Math.min(1, Math.max(0.05, Math.min((rootEl.clientWidth - 8) / dev.offsetWidth, byHeight)));
      // Fit centres the frame; the real size starts at the left and scrolls sideways.
      dev.style.left = full ? "0" : "";
      dev.style.transformOrigin = full ? "top left" : "";
      dev.style.transform = full ? "none" : `translateX(-50%) scale(${z})`;
      dev.style.setProperty("--z", z);
      stage.style.overflowX = full ? "auto" : "";
      stage.style.height = `${dev.offsetHeight * z + 28}px`;
    }

    // Where the judge's screen starts in the page, and what the page keeps under it: the CSS sizes a tablet's screen to the
    // rest of the window, and Review's scoring zone to what is under its top.
    function frame() {
      const screen = mode === "judge" && rootEl.querySelector(".rj-judge");
      if (!screen) return;
      const around = rootEl.closest(".page");
      screen.style.setProperty("--rj-top", `${Math.round(screen.getBoundingClientRect().top + root.scrollY)}px`);
      screen.style.setProperty("--rj-bottom", around ? getComputedStyle(around).paddingBottom : "0px");
    }
    function place() {
      frame();
      rootEl.querySelectorAll(".rj-grid[data-flow]").forEach(flowGrid);
      rootEl.querySelectorAll(".rj-grid[data-fit] > .rj-tile").forEach(fitTile);
      // Try it's tablet never scrolls: the signing section is scaled into its window.
      const sign = rootEl.querySelector('.rj-try[data-fit] .rj-viewport[data-zone="sign"] > .rj-zone-sign');
      if (sign) {
        sign.style.cssText = "";
        const s = Math.min(1, sign.parentElement.clientHeight / sign.scrollHeight);
        sign.style.cssText = `width:${100 / s}%;transform:scale(${s});transform-origin:0 0`;
      }
    }
    // Lays out every grid now, and again (a frame later) whenever its size or a stacked tile's content changes: the window
    // resized, a font arrived, a text wrapped. Only what changed is written, so the second pass is a no-op.
    function layout() {
      place();
      if (!root.ResizeObserver) return;
      if (!tileObserver) tileObserver = new ResizeObserver(relayout);
      tileObserver.disconnect();
      rootEl.querySelectorAll(".rj-grid[data-fit], .rj-grid[data-flow] > .rj-tile > .rj-tile-body").forEach((n) => tileObserver.observe(n));
    }
    function relayout() {
      if (queued) return;
      queued = requestAnimationFrame(() => { queued = 0; place(); });
    }
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(relayout);

    // Next: sign scrolls to the signing section (or the way back); focus follows so a keyboard user lands in it.
    function scrollZone(sel) {
      const zone = rootEl.querySelector(sel);
      if (!zone) return;
      if (mode === "try") { // its window shows one zone at a time
        state.zone = sel === ".rj-zone-sign" ? "sign" : "score";
        render();
        rootEl.querySelector(sel).focus({ preventScroll: true });
        return;
      }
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
      if (!n || mode === "design") return;
      dispatch({ type: "input", key: n.dataset.in, value: n.type === "checkbox" ? n.checked : n.value, kind: e.type });
    }

    rootEl.addEventListener("click", onClick);
    rootEl.addEventListener("keydown", onKey);
    rootEl.addEventListener("input", onInput);
    rootEl.addEventListener("change", onInput);
    rootEl.addEventListener("load", relayout, true); // a photo changes the room its tile needs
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
      relayout();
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
      setSize(s) { size = s || null; render(); },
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
        rootEl.removeEventListener("load", relayout, true);
        root.removeEventListener("resize", onResize);
        if (observer) observer.disconnect();
        if (tileObserver) tileObserver.disconnect();
        cancelAnimationFrame(queued);
        rootEl.innerHTML = "";
      },
    };
  }

  // --- measuring a group ---------------------------------------------------------------------------

  // `read(tile, body)` of a tile drawn in a hidden design frame: `width` is the tile's CSS width (px or "max-content").
  function drawn(bundle, id, width, device, read) {
    const ctx = ctxFor(bundle, { mode: "design", device, page: "scoring" });
    const box = document.createElement("div");
    box.className = "rj rj-design";
    box.style.cssText = `${cssVars(bundle)};position:absolute;left:-10000px;top:0;visibility:hidden;pointer-events:none`;
    const fixed = id.startsWith("f:");
    const cls = fixed ? `rj-tile-fixed rj-t-${id.slice(2)}` : "rj-tile-card";
    const css = typeof width === "number" ? `${width}px` : width;
    box.innerHTML = `<div class="rj-grid" data-page="scoring" data-device="${device}" style="width:${bundle.tiles.grid.width[device]}px"><div class="rj-tile ${cls}" style="left:0;top:0;width:${css}"><div class="rj-tile-body">${fixed ? tileBody(ctx, id) : J.blocks.groupTile(ctx, id)}</div></div></div>`;
    document.body.appendChild(box);
    try {
      return read(box.querySelector(".rj-tile"), box.querySelector(".rj-tile-body"));
    } finally {
      box.remove();
    }
  }

  // The px height a tile's content needs at tile width `width` (the whole tile: border and padding too): the tile
  // body drawn with the tile's own markup and CSS (design mode, as the designer's preview) in a hidden box of that
  // width, so the heading and the wrapping row of blocks lay out exactly as in the tile. `id` is a group's id or a
  // fixed tile's ref ("f:sc_clock", "f:sc_stretches": the clock with its ▶, the stretch numbers of the map or a sample).
  // The caller snaps it up to the grid. Cached per screen, id, width and device; a screen changed by the designer is a new object.
  const measured = new WeakMap();
  function measureGroup(bundle, id, width, device) {
    device = device || "land";
    const key = `${id}|${width}|${device}`;
    let cache = measured.get(bundle.screen);
    if (!cache) measured.set(bundle.screen, (cache = new Map()));
    if (cache.has(key)) return cache.get(key);
    const height = drawn(bundle, id, width, device, (tile, body) => Math.ceil(body.getBoundingClientRect().height));
    if (!document.fonts || document.fonts.status === "loaded") cache.set(key, height); // a font still loading changes the text
    return height;
  }

  // The least width a tile can be drawn at without cutting its content: the tile laid out at its max-content width, its
  // border and padding included (for the clock, the ▶'s right edge plus the tile's inner padding). The caller snaps it up.
  function measureMinWidth(bundle, id, device) {
    device = device || "land";
    const key = `${id}|min-width|${device}`;
    let cache = measured.get(bundle.screen);
    if (!cache) measured.set(bundle.screen, (cache = new Map()));
    if (cache.has(key)) return cache.get(key);
    const width = drawn(bundle, id, "max-content", device, (tile) => Math.ceil(tile.getBoundingClientRect().width));
    if (!document.fonts || document.fonts.status === "loaded") cache.set(key, width);
    return width;
  }

  J.Renderer = { create, tileBody, measureGroup, measureMinWidth, designedSize };
})(window);
