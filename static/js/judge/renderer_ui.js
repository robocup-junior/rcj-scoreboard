/*
 * The small pieces every judge screen part is built from (renderer*.js, map_view.js, app.js,
 * clock.js): escaping, the run clock's arithmetic, buttons, pills, the stepper and the page header.
 * Pure functions of their arguments and of a draw context `ctx` (see renderer.js: `ctx.design` draws
 * look-alikes that cannot be tapped, `ctx.ro` a locked run).
 *
 * Browser: window.RCJJudge.util; also creates the registries RCJJudge.pages / .maps / .tiles.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.pages = J.pages || {}; // page name -> (ctx) => html (the header, banners and the grid)
  J.maps = J.maps || {};
  J.tiles = J.tiles || {}; // "f:<fixed id>" -> (ctx) => html of that tile's body

  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const two = (n) => String(n).padStart(2, "0");
  const mmss = (s) => {
    s = Math.max(0, Math.floor(s || 0));
    return `${two(Math.floor(s / 60))}:${two(s % 60)}`;
  };
  // "4 minutes late", "starts in 3 minutes", "on time" from the scheduled and the current instant.
  function lateText(scheduledMs, nowMs) {
    if (!scheduledMs) return "";
    const m = Math.round((nowMs - scheduledMs) / 60000);
    const n = (k) => `${k} minute${k === 1 ? "" : "s"}`;
    return m > 0 ? `${n(m)} late` : m < 0 ? `starts in ${n(-m)}` : "on time";
  }
  // Seconds of run time at `nowMs`: the recorded time once the run has ended, else the running clock.
  function elapsed(b, s, nowMs) {
    const c = s.clock || {};
    if (c.seconds != null) return c.seconds;
    if (!c.started_ms) return 0;
    const sec = Math.max(0, (nowMs - c.started_ms) / 1000);
    return b.limit != null ? Math.min(sec, b.limit) : sec;
  }
  const ended = (s) => (s.clock || {}).seconds != null;
  const limitReached = (b, s, nowMs) =>
    b.limit != null && !!(s.clock || {}).started_ms && elapsed(b, s, nowMs) >= b.limit && !ended(s);
  const running = (b, s, nowMs) => !!(s.clock || {}).started_ms && !ended(s) && !limitReached(b, s, nowMs);

  const dataAttrs = (data) =>
    Object.keys(data || {}).map((k) => ` data-${k}="${esc(data[k])}"`).join("");

  // A button for a judge; a look-alike span in design mode (nothing in a design preview can be tapped).
  function btn(ctx, label, data, cls, extra) {
    if (ctx.design) return `<span class="rj-btn ${cls || ""}" aria-hidden="true">${label}</span>`;
    const disabled = (extra && extra.disabled) || (ctx.ro && !(extra && extra.always));
    const pressed = extra && extra.pressed != null ? ` aria-pressed="${extra.pressed}"` : "";
    const aria = extra && extra.aria ? ` aria-label="${esc(extra.aria)}"` : "";
    const current = extra && extra.current ? ` aria-current="step"` : "";
    const title = extra && extra.title ? ` title="${esc(extra.title)}"` : "";
    return `<button type="button" class="rj-btn ${cls || ""}"${dataAttrs(data)}${pressed}${aria}${current}${title}${disabled ? " disabled" : ""}>${label}</button>`;
  }
  const linkBtn = (ctx, label, href, cls) =>
    ctx.design || ctx.frame || !href ? `<span class="rj-btn ${cls || ""}" aria-hidden="true">${label}</span>` : `<a class="rj-btn ${cls || ""}" href="${esc(href)}">${label}</a>`;
  const pill = (text, tone) => `<span class="rj-pill ${tone || ""}">${text}</span>`;

  // − n + for a counter; `act(op)` gives the data of the tap, `linked` false greys it out.
  function stepper(ctx, label, n, bounds, act, linked) {
    const off = !linked;
    return `<div class="rj-stepper">${btn(ctx, "−", act("dec"), "rj-sq", { disabled: off || n <= bounds.min, aria: `One less: ${label}` })}<span class="rj-n" role="status" aria-live="polite" aria-label="${esc(label)}: ${n}">${n}</span>${btn(ctx, "+", act("inc"), "rj-sq", { disabled: off || (bounds.max != null && n >= bounds.max), aria: `One more: ${label}` })}</div>`;
  }

  // --- the save pill -----------------------------------------------------------------------------

  const syncText = (sync) => {
    sync = sync || { state: "saved" };
    if (sync.state === "saved") return `Saved${sync.at ? " · " + sync.at : ""}`;
    if (sync.state === "stopped") return sync.message || "Not saved";
    return "Not saved yet · retrying";
  };
  function syncHtml(sync) {
    sync = sync || { state: "saved" };
    const tone = sync.state === "saved" ? "ok" : sync.state === "stopped" ? "danger" : "warn";
    const mark = sync.state === "saved" ? "✓" : sync.state === "stopped" ? "✕" : "…";
    return `<span class="rj-pill rj-sync ${tone}" role="status" aria-live="polite">${mark} ${esc(syncText(sync))}</span>`;
  }
  const syncPill = (ctx) => syncHtml(ctx.s.sync);
  // Changes the pills only: a save finishing must not redraw the page under a finger on a pad.
  function patchSync(rootEl, sync) {
    rootEl.querySelectorAll(".rj-sync").forEach((n) => {
      const tmp = document.createElement("div");
      tmp.innerHTML = syncHtml(sync);
      n.className = tmp.firstChild.className;
      n.textContent = tmp.firstChild.textContent;
    });
  }

  // --- page header and banners (never a tile) -----------------------------------------------------

  function head(ctx, title, sub, side, back) {
    return `<header class="rj-head"><div class="rj-head-main">${back || ""}<div><h1 class="rj-title">${esc(title)}</h1>${sub ? `<div class="rj-sub">${esc(sub)}</div>` : ""}</div></div><div class="rj-head-side">${side || ""}</div></header>`;
  }
  const runSub = (run) => [run.reference, run.round, run.field].filter(Boolean).join(" · ");

  function lockedBanner(ctx) {
    if (!ctx.run.locked) return "";
    return `<div class="rj-banner">Submitted and locked. Only the committee or an organizer can reopen it.${ctx.run.disputed ? " " + pill("⚠ Disputed", "danger") : ""}</div>`;
  }

  // The run clock: elapsed and left (clock.js keeps [data-el] and [data-left] ticking), Start clock.
  function clockBlock(ctx, withStart) {
    const { b, s } = ctx;
    const now = ctx.nowMs();
    const el = ctx.design ? 192 : elapsed(b, s, now);
    const left = b.limit != null ? Math.max(0, b.limit - el) : null;
    const state = ended(s) ? pill(`✓ Ended at ${mmss(s.clock.seconds)}`, "ok") : limitReached(b, s, now) ? pill("✕ Limit reached", "danger") : running(b, s, now) ? pill("● Clock running", "warn") : "";
    const start = (!(s.clock || {}).started_ms || ctx.design) && withStart ? btn(ctx, "▶", { a: "start-clock" }, "rj-icon rj-fill", { aria: "Start clock", title: "Start clock" }) : "";
    // The digits, the state pill and the ▶ share one row that never wraps. The ▶ is there until the clock has started, the
    // pill after it, so the row keeps its height and the tile no spare room: it is as tall as its content.
    return `<div class="rj-clock"><div class="rj-clock-row"><div><div class="rj-k">Elapsed</div><div class="rj-time" data-el>${mmss(el)}</div></div>${left == null ? "" : `<div><div class="rj-k">Time left</div><div class="rj-time" data-left>${mmss(left)}</div></div>`}${state ? `<div class="rj-clock-state">${state}</div>` : ""}${start}</div></div>`;
  }

  J.util = { esc, two, mmss, lateText, elapsed, ended, running, limitReached, dataAttrs, btn, linkBtn, pill, stepper, syncHtml, syncPill, patchSync, head, runSub, lockedBanner, clockBlock };
})(window);
