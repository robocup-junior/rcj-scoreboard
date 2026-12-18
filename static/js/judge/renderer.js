/*
 * The judge screen drawn from a bundle (rescue.judge.bundle.build): the Start, Scoring and Review
 * pages of the judge, and the same pages as the designer's live preview. One renderer, two modes.
 *
 *   const view = RCJJudge.Renderer.create(root, {
 *     bundle,                    // rescue.judge.bundle JSON (+ bundle.run for a judge page)
 *     mode: "judge" | "design",
 *     device: "land" | "port" | "phone",   // design only: the frame the page is drawn in
 *     onSelect({ t, id }),       // design: a region was chosen ("el", "chip", "sec", "fixed", "add"); null = Esc
 *     onAction(action),          // judge: { type, ...data } for every tap (see app.js)
 *     nowMs(),                   // judge: the server's clock
 *   });
 *   view.setPage("start" | "scoring" | "review");
 *   view.setScreen(screenLayout);   // the designer's changed layout
 *   view.setBundle(bundle);         // a whole new bundle (rules or controls changed)
 *   view.setSelection({ t, id } | null);
 *   view.setState(state);           // judge: the judge log v2 plus { round, selected_row, floor, sync, score, ui }
 *   view.setDevice("land" | "port" | "phone");
 *   view.setZoom("fit" | "full"); // design: the whole frame in view (opts.fitHeight() = visible height), or real size (scrolls)
 *   view.refit();                 // design: after the window or the page above the preview changed size
 *   view.destroy();
 *
 * Design mode draws sample state and no taps: every region is a focusable button with
 * data-sel="el:<id>" | "chip:<id>" | "sec:<id>" | "fixed:<name>" | "add:<section id>" (the FIXED names
 * and what each says are in RCJJudge.Renderer.FIXED), is-selected when chosen. Arrow keys move
 * between regions (one Tab stop); Enter or Space chooses; Escape clears the choice.
 *
 * Needs model.js first; renderer_review.js, map_view.js, map_line.js and map_maze.js register
 * their pages and maps into RCJJudge.pages / RCJJudge.maps. Browser: window.RCJJudge.Renderer.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  J.pages = J.pages || {};
  J.maps = J.maps || {};
  const M = J.Model;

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
  const running = (b, s, nowMs) => !!(s.clock || {}).started_ms && !ended(s) && !limitReached(b, s, nowMs);
  const limitReached = (b, s, nowMs) =>
    b.limit != null && !!(s.clock || {}).started_ms && elapsed(b, s, nowMs) >= b.limit && !ended(s);

  const FIXED = {
    st_checks: { title: "Checks", why: "The team name, photos and inspection come from registration. The judge confirms each one; a check that is not correct blocks the run until it is fixed." },
    st_clock: { title: "Run clock", why: "The run limit comes from the rules. The judge starts the clock; once started it cannot be paused or reset." },
    st_noshow: { title: "No show", why: "No show sets the run time to the limit and the score to 0, after a confirm." },
    st_advance: { title: "Start scoring", why: "Advance counts the team as showed up. It stays off until every check is confirmed and none is blocked." },
    sc_map: { title: "Map", why: "The map and its chips come from the run's map and the element types on it. Change what a chip shows by choosing it." },
    sc_head: { title: "Stretch", why: "One stretch of the route at a time: its number, its checkpoint answer and the buttons to move between stretches." },
    sc_tile: { title: "Selected tile", why: "The numbers the judge enters on a tile the judge selected on the map, such as visits to a blue tile." },
    sc_clock: { title: "Clock", why: "The run clock. The limit comes from the rules." },
    sc_foot: { title: "Undo, history and score", why: "Undo, History, Tick everything and the server's score so far." },
    sc_end: { title: "End of run", why: "End of run stops the clock; it is the only way to end early. Then the judge goes on to review and sign." },
    rv_list: { title: "What was scored", why: "Everything scored, in the order of the Scoring page, with Edit for corrections until the captain signs." },
    rv_score: { title: "Score", why: "The server's score and how it adds up." },
    rv_sign: { title: "Signatures", why: "The judge and the captain sign here; then the judge submits and the run is locked." },
  };

  const DEMO = {
    id: 0, reference: "Run 12", team_name: "Sparks Bergen", team_photo: null, robot_photo: null,
    round: "Round 1", field: "Field 2", scheduled_iso: null, scheduled_label: "10:20", status: "pending",
    locked: false, inspection: { state: "passed", message: "", blocked: false, url: "" },
    draft: {}, signatures: {}, result: null, disputed: false, urls: {}, csrf: "", now_ms: 0,
  };

  // --- small builders ----------------------------------------------------------------------------

  const dataAttrs = (data) =>
    Object.keys(data || {}).map((k) => ` data-${k}="${esc(data[k])}"`).join("");

  // A button in judge mode; a look-alike span in design mode (nothing in a preview can be tapped).
  function btn(ctx, label, data, cls, extra) {
    if (ctx.design) return `<span class="rj-btn ${cls || ""}" aria-hidden="true">${label}</span>`;
    const disabled = (extra && extra.disabled) || (ctx.ro && !(extra && extra.always));
    const pressed = extra && extra.pressed != null ? ` aria-pressed="${extra.pressed}"` : "";
    const aria = extra && extra.aria ? ` aria-label="${esc(extra.aria)}"` : "";
    return `<button type="button" class="rj-btn ${cls || ""}"${dataAttrs(data)}${pressed}${aria}${disabled ? " disabled" : ""}>${label}</button>`;
  }
  const linkBtn = (ctx, label, href, cls) =>
    ctx.design || !href ? `<span class="rj-btn ${cls || ""}" aria-hidden="true">${label}</span>` : `<a class="rj-btn ${cls || ""}" href="${esc(href)}">${label}</a>`;
  const pill = (text, tone) => `<span class="rj-pill ${tone || ""}">${text}</span>`;

  const isSel = (ctx, t, id) => !!ctx.sel && ctx.sel.t === t && ctx.sel.id === id;
  const selAttrs = (ctx, t, id, label) =>
    ` data-sel="${t}:${esc(id)}" tabindex="-1" role="button" aria-pressed="${isSel(ctx, t, id)}" aria-label="${esc(label)}"`;

  // A fixed region: grey dots and a "Fixed" tag in the designer, nothing at all for a judge.
  function fixed(ctx, name, inner, cls) {
    if (!ctx.design) return `<div class="${cls || ""}">${inner}</div>`;
    const f = FIXED[name];
    return `<div class="rj-reg rj-fixed ${cls || ""}${isSel(ctx, "fixed", name) ? " is-selected" : ""}"${selAttrs(ctx, "fixed", name, `${f.title}, fixed, read why`)}><span class="rj-reg-tag">Fixed</span>${inner}</div>`;
  }

  const KIND = { checkbox: "Checkbox", counter: "Counter", yesno: "Yes/No question", text: "Instruction text", list: "List" };
  const changesScores = (b, el) => {
    const c = el.link && el.link.control && b.controls[el.link.control];
    return !!c && (c.when || []).some((rule) => (rule.do || []).some((a) => a.op === "add" || a.op === "set" || a.op === "at_least"));
  };

  // --- elements -----------------------------------------------------------------------------------

  // Sample values for the designer's preview.
  function sampleValue(el) {
    return el.kind === "counter" ? 1 : el.kind === "list" ? [{ _s: 1 }, { _s: 1 }, { _s: 2 }] : undefined;
  }
  const value = (ctx, el, r) => (ctx.design ? sampleValue(el) : M.elementValue(ctx.b, ctx.s, el, r));

  function stepper(ctx, el, r, n, bounds, linked) {
    const act = (op) => ({ a: "el", id: el.id, op, round: r ? r.id : "" });
    const off = !linked;
    return `<div class="rj-stepper">${btn(ctx, "−", act("dec"), "rj-sq", { disabled: off || n <= bounds.min, aria: `One less: ${el.label}` })}<span class="rj-n" role="status" aria-live="polite" aria-label="${esc(el.label)}: ${n}">${n}</span>${btn(ctx, "+", act("inc"), "rj-sq", { disabled: off || (bounds.max != null && n >= bounds.max), aria: `One more: ${el.label}` })}</div>`;
  }

  // Yes/No; after No the question of the "run ended here" control, if the rules have one.
  function yesnoBody(ctx, el, r, linked) {
    const b = ctx.b;
    const act = (op) => ({ a: "el", id: el.id, op, round: r ? r.id : "" });
    const path = linked ? M.elementPath(b, el, r) : null;
    const v = ctx.design ? undefined : path ? M.get(ctx.s, path) : undefined;
    if (el.enter === "checkbox") {
      return `<div class="rj-yn">${btn(ctx, `<span class="rj-box" aria-hidden="true">${v === true ? "✓" : ""}</span> ${esc(el.label)}`, act("toggle"), `rj-toggle ${v === true ? "is-on" : ""}`, { pressed: v === true, disabled: !linked })}</div>`;
    }
    let html = `<div class="rj-label">${esc(el.label)}</div><div class="rj-yn">${btn(ctx, "✓ Yes", act("yes"), `rj-main ${v === true ? "is-yes" : ""}`, { pressed: v === true, disabled: !linked })}${btn(ctx, "✕ No", act("no"), `rj-main ${v === false ? "is-no" : ""}`, { pressed: v === false, disabled: !linked })}</div>`;
    const ender = M.closesLater(b);
    const id = (el.link || {}).control;
    if (ender && id && id !== ender && !ctx.design && v === false && b.controls[id].per === "round") {
      const how = M.controlValue(ctx.s, ender, M.controlRow(b, ender, r));
      const ask = (value) => ({ a: "ended", round: r ? r.id : "", how: value });
      const last = M.isLastRound(b, r);
      html += `<div class="rj-label rj-gap">The checkpoint was not reached. What happened?</div><div class="rj-col">${last ? "" : btn(ctx, `${how === false ? "✓ " : ""}Robot moved on to the next checkpoint`, ask("moved"), "rj-main rj-wide", { pressed: how === false })}${btn(ctx, `${how === true ? "✓ " : ""}The run ended here`, ask("ended"), "rj-main rj-wide", { pressed: how === true })}</div>`;
    }
    return html;
  }

  function listBody(ctx, el, r, linked) {
    const b = ctx.b;
    const choice = ctx.design ? { key: "_s", options: [{ key: "live", label: "Live" }, { key: "dead", label: "Dead" }], limit: {} } : M.listChoice(b, el);
    const rows = value(ctx, el, r);
    const lab = `<div class="rj-label">${esc(el.label)}</div>`;
    if (!choice) return `${lab}<p class="rj-note">Nothing to add: the rules give this list no choice to make.</p>`;
    const buttons = choice.options
      .map((o) => {
        const cap = choice.limit[o.key];
        const full = !ctx.design && cap != null && M.countOf(rows, choice.key, o.key) >= cap;
        return btn(ctx, `+ ${esc(o.label)}`, { a: "el", id: el.id, op: `add:${o.key}`, round: "" }, "rj-main rj-grow", { disabled: !linked || full });
      })
      .join("");
    const items = rows
      .map((row, i) => {
        const word = ctx.design ? (row._s === 2 ? "Dead" : "Live") : M.optionLabel(b, el, row[choice.key]);
        return `<li><span><b>${i + 1}.</b> ${esc(word)}</span>${btn(ctx, "Remove", { a: "el", id: el.id, op: `remove:${i}`, round: "" }, "", { aria: `Remove ${word} ${i + 1}`, disabled: !linked })}</li>`;
      })
      .join("");
    return `${lab}<div class="rj-plus">${buttons}</div><ol class="rj-list">${items || `<li class="rj-note">None yet.</li>`}</ol>`;
  }

  function elementBody(ctx, el) {
    const b = ctx.b;
    const r = ctx.design ? M.round(b, ctx.s) : M.round(b, ctx.s);
    const linked = ctx.design || !!M.elementPath(b, el, r) || el.kind === "text";
    switch (el.kind) {
      case "text":
        return `<p class="rj-text">${esc(el.label)}</p>`;
      case "counter": {
        const n = value(ctx, el, r);
        const fx = ctx.design ? null : M.controlEffect(b, ctx.s, el, r);
        const bounds = ctx.design ? { min: 0, max: null } : M.bounds(b, el, r);
        if (fx && fx.set != null) {
          const clear = btn(ctx, "Clear the answer", { a: "clear-answer", id: fx.by, round: r.id }, "rj-link");
          return `<div class="rj-label">${esc(el.label)}</div>${stepper(ctx, el, r, fx.set, bounds, false)}<div class="rj-note">Set to ${fx.set} because the checkpoint was not reached. Switch back to Yes or clear it to change. ${clear}</div>`;
        }
        if (fx && fx.done) {
          const clear = btn(ctx, "Clear the answer", { a: "clear-answer", id: fx.by, round: r.id }, "rj-link");
          return `<div class="rj-label">${esc(el.label)}</div>${stepper(ctx, el, r, n, bounds, false)}<div class="rj-note">Final: the checkpoint was reached. Clear the answer to change it. ${clear}</div>`;
        }
        if (fx && fx.atLeast != null) {
          const shown = M.resolveEntry({ ...fx, set: null }, n, bounds);
          const floor = shown <= fx.atLeast;
          const clear = btn(ctx, "Clear the answer", { a: "clear-answer", id: fx.by, round: r.id }, "rj-link");
          return `<div class="rj-label">${esc(el.label)}</div>${stepper(ctx, el, r, shown, { min: floor ? shown : bounds.min, max: bounds.max }, linked)}<div class="rj-note">${floor ? `At least ${fx.atLeast} because the checkpoint was not reached.` : `${shown} is more than the ${fx.atLeast} the checkpoint answer asks for.`} ${clear}</div>`;
        }
        const plus = fx && fx.add ? `<div class="rj-note">+${fx.add} from the checkpoint answer</div>` : "";
        return `<div class="rj-label">${esc(el.label)}</div>${stepper(ctx, el, r, n, bounds, linked)}${plus}`;
      }
      case "checkbox": {
        const path = ctx.design ? null : M.elementPath(b, el, r);
        const on = !!path && M.get(ctx.s, path) === true;
        return `<div class="rj-yn">${btn(ctx, `<span class="rj-box" aria-hidden="true">${on ? "✓" : ""}</span> ${esc(el.label)}`, { a: "el", id: el.id, op: "toggle", round: r ? r.id : "" }, `rj-toggle ${on ? "is-on" : ""}`, { pressed: on, disabled: !linked })}</div>`;
      }
      case "yesno":
        return yesnoBody(ctx, el, r, linked);
      case "list":
        return listBody(ctx, el, r, linked);
      default:
        return "";
    }
  }

  function tagFor(ctx, el) {
    if (!el.link && el.kind !== "text") return `<span class="rj-reg-tag rj-tag-warn is-always">${KIND[el.kind]} · Not linked</span>`;
    const scores = changesScores(ctx.b, el);
    const control = el.link && el.link.control;
    return `<span class="rj-reg-tag${scores ? " rj-tag-warn is-always" : ""}">${control ? "Control" : KIND[el.kind]}${scores ? " · Changes scores" : ""}</span>`;
  }

  function elementHtml(ctx, el) {
    const body = elementBody(ctx, el);
    if (!ctx.design) return `<div class="rj-el${!el.link && el.kind !== "text" ? " is-unlinked" : ""}">${body}</div>`;
    const unlinked = !el.link && el.kind !== "text";
    return `<div class="rj-el rj-edit${isSel(ctx, "el", el.id) ? " is-selected" : ""}${unlinked ? " is-unlinked" : ""}"${selAttrs(ctx, "el", el.id, `${el.label || "Untitled element"}, ${KIND[el.kind]}, change`)}>${tagFor(ctx, el)}${body}</div>`;
  }

  // The elements of one section (and, in the designer, the section as an editable region).
  function sectionHtml(ctx, page, section) {
    const els = ctx.b.screen.elements.filter((e) => e.page === page && e.section === section.id);
    if (!ctx.design) {
      if (!els.length || !M.sectionShown(ctx.b, ctx.s, section)) return "";
      return `<section class="rj-card rj-section"><h3>${esc(section.name)}</h3>${els.map((e) => elementHtml(ctx, e)).join("")}</section>`;
    }
    const sel = isSel(ctx, "sec", section.id);
    const flag = section.show === "last_round" ? " · last stretch only" : "";
    return `<div class="rj-reg rj-edit rj-sec${sel ? " is-selected" : ""}"${selAttrs(ctx, "sec", section.id, `${section.name} section, change`)}><span class="rj-reg-tag">${esc(section.name)}${flag} · change</span>${els.map((e) => elementHtml(ctx, e)).join("")}${els.length ? "" : `<div class="rj-note">Nothing here yet.</div>`}<button type="button" class="rj-add${isSel(ctx, "add", section.id) ? " is-selected" : ""}" data-sel="add:${esc(section.id)}" tabindex="-1">+ Add element</button></div>`;
  }
  const sectionsHtml = (ctx, page) => ctx.b.screen.pages[page].sections.map((s) => sectionHtml(ctx, page, s)).join("");

  // --- shared page parts --------------------------------------------------------------------------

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

  function head(ctx, title, sub, side, back) {
    return `<header class="rj-head"><div class="rj-head-main">${back || ""}<div><h1 class="rj-title">${esc(title)}</h1><div class="rj-sub">${esc(sub)}</div></div></div><div class="rj-head-side">${side || ""}</div></header>`;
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
    const start = !(s.clock || {}).started_ms && !ctx.design && withStart ? btn(ctx, "Start clock", { a: "start-clock" }, "rj-main rj-fill") : "";
    return `<div class="rj-clock"><div><div class="rj-k">Elapsed</div><div class="rj-time" data-el>${mmss(el)}</div></div>${left == null ? "" : `<div><div class="rj-k">Time left</div><div class="rj-time" data-left>${mmss(left)}</div></div>`}${state}${start}</div>`;
  }

  // --- Start page ---------------------------------------------------------------------------------

  const REASONS = {
    name: ["The name is different from the team's", "The name is misspelled"],
    team: ["The photo shows another team", "The photo is missing or unreadable"],
    robot: ["The robot is not the one in the photo", "The photo is missing or unreadable"],
  };
  const CHECKS = [["name", "Team name"], ["team", "Team photo"], ["robot", "Robot photo"]];
  // The photo checks are asked only where the league inspects; a photo that does not exist cannot be confirmed.
  const checksFor = (run) => CHECKS.filter(([k]) => k === "name" || (run.inspection || {}).state !== "none");
  const photoMissing = (run, k) => (k === "team" && !run.team_photo) || (k === "robot" && !run.robot_photo);

  function photo(url, what) {
    return url ? `<img class="rj-photo" src="${esc(url)}" alt="${esc(what)}">` : `<div class="rj-photo rj-photo-none">No ${esc(what.toLowerCase())} yet</div>`;
  }

  function checkBody(ctx, key) {
    const run = ctx.run;
    if (key === "name") return `<div class="rj-bigname">${esc(run.team_name)}</div>`;
    return key === "team" ? photo(run.team_photo, "Team photo") : photo(run.robot_photo, "Robot photo");
  }

  function checkCard(ctx, key, title) {
    const st = (ctx.s.start.checks || {})[key];
    const body = checkBody(ctx, key);
    const act = (a) => ({ a, k: key });
    if (photoMissing(ctx.run, key)) {
      return `<div class="rj-card is-bad"><h3>${title} ${pill("✕ No photo", "danger")}</h3>${body}<p><b>The run is blocked.</b> Ask the inspection desk to add the photo, then press Check again.</p>${btn(ctx, "Check again", { a: "insp-again" }, "rj-main", { always: true })}</div>`;
    }
    if (st === "bad") {
      return `<div class="rj-card is-bad"><h3>${title} ${pill("✕ Not correct", "danger")}</h3>${body}<p><b>${esc((ctx.s.start.reasons || {})[key] || "")}</b></p><p><b>The run is blocked.</b> Ask the registration desk to fix it, then press Check again. A judge cannot override this.</p>${btn(ctx, "Check again", act("check-again"), "rj-main", { always: true })}</div>`;
    }
    if (ctx.s.ui && ctx.s.ui.asking === key) {
      const reasons = REASONS[key].map((text, i) => btn(ctx, esc(text), { a: "check-bad", k: key, i }, "rj-wide")).join("");
      return `<div class="rj-card"><h3>${title} · what is wrong?</h3>${body}<div class="rj-col">${reasons}${btn(ctx, "Cancel", { a: "check-ask", k: "" }, "rj-link")}</div></div>`;
    }
    const choose = st === "ok"
      ? btn(ctx, "Undo", act("check-undo"), "")
      : `${btn(ctx, "✓ That's correct", act("check-ok"), "rj-main rj-ok")}${btn(ctx, "Not correct…", act("check-ask"), "rj-main")}`;
    return `<div class="rj-card ${st === "ok" ? "is-good" : ""}"><h3>${title} ${st === "ok" ? pill("✓ Confirmed", "ok") : ""}</h3>${body}<div class="rj-row">${choose}</div></div>`;
  }

  function inspectionCard(ctx) {
    const i = ctx.run.inspection || { state: "none" };
    if (i.state === "none") return "";
    const open = i.url ? linkBtn(ctx, "Open the inspection", i.url, "") : "";
    if (i.state === "passed") return `<div class="rj-card is-good"><h3>Inspection ${pill("✓ Passed", "ok")}</h3><p class="rj-note">${esc(i.message || "Set by the inspection desk. You cannot change it.")}</p></div>`;
    const again = btn(ctx, "Check again", { a: "insp-again" }, "rj-main", { always: true });
    const word = i.state === "missing" ? "Not inspected" : "Not passed";
    return `<div class="rj-card${i.blocked ? " is-bad" : ""}"><h3>Inspection ${pill(`${i.blocked ? "✕" : "⚠"} ${word}`, i.blocked ? "danger" : "warn")}</h3><p><b>${esc(i.message || "The inspection desk has not passed this robot.")}</b></p>${i.blocked ? `<p><b>The run is blocked.</b> Send the team to the inspection desk, then press Check again.</p>` : `<p>This does not block the run.</p>`}<div class="rj-row">${again}${open}</div></div>`;
  }

  // Why Advance is off: the first thing the judge has to do, or "" when it is on.
  function advanceBlock(ctx) {
    const checks = ctx.s.start.checks || {};
    const i = ctx.run.inspection || {};
    const mine = checksFor(ctx.run);
    if (mine.some(([k]) => checks[k] === "bad" || photoMissing(ctx.run, k)) || i.blocked) return "Blocked: fix the red items first.";
    if (!mine.every(([k]) => checks[k] === "ok")) return mine.length > 1 ? "Confirm the team name, the team photo and the robot photo first." : "Confirm the team name first.";
    return "";
  }

  function pageStart(ctx) {
    const { run, b, s } = ctx;
    const now = ctx.nowMs();
    const checks = s.start.checks || {};
    const mine = checksFor(run);
    const cards = mine.map(([k, t]) => checkCard(ctx, k, t)).join("");
    const confirmAll = mine.some(([k]) => checks[k] !== "ok" && checks[k] !== "bad" && !photoMissing(run, k))
      ? btn(ctx, "Confirm all", { a: "check-all" }, "") : "";
    const left = `${fixed(ctx, "st_checks", `<div class="rj-row rj-between"><h2>Check the team</h2>${confirmAll}</div><div class="rj-checks">${cards}${inspectionCard(ctx)}</div>`)}${sectionsHtml(ctx, "start")}`;
    const lim = b.limit;
    const over = limitReached(b, s, now);
    const sched = run.scheduled_iso ? Date.parse(run.scheduled_iso) : 0;
    const clock = `<div class="rj-card">${over ? `<div class="rj-banner is-bad">✕ The time limit of ${mmss(lim)} is reached. If the team is not here, mark No show.</div>` : ""}<h2>Run clock</h2>
      <div class="rj-kv"><span>Scheduled</span><b>${esc(run.scheduled_label || "")}${sched ? ` · <span data-late>${esc(lateText(sched, now))}</span>` : ""}</b></div>
      <div class="rj-kv"><span>Time limit</span><b>${lim == null ? "No limit" : `${mmss(lim)} · from the rules`}</b></div>
      ${clockBlock(ctx, false)}
      <div class="rj-row">${(s.clock || {}).started_ms ? "" : btn(ctx, "Start clock", { a: "start-clock" }, "rj-main rj-fill")}</div>
      <p class="rj-note">The clock can run before the team arrives. Once started it cannot be paused or reset.</p></div>`;
    const noShow = btn(ctx, "No show", { a: "no-show" }, `rj-main rj-wide ${over ? "rj-danger" : "rj-danger-o"}`);
    const why = advanceBlock(ctx);
    const adv = btn(ctx, "Team is here · start scoring →", { a: "advance" }, "rj-main rj-fill rj-wide", { disabled: !!why });
    const right = `${fixed(ctx, "st_clock", clock)}${fixed(ctx, "st_noshow", noShow, "rj-gap")}${fixed(ctx, "st_advance", `${adv}${why && !ctx.ro ? `<p class="rj-note">${why}</p>` : ""}`, "rj-gap")}`;
    const back = !ctx.design && run.urls.schedule ? linkBtn(ctx, "← My schedule", run.urls.schedule, "") : "";
    return `${head(ctx, run.team_name, runSub(run) + (run.scheduled_label ? ` · scheduled ${run.scheduled_label}` : ""), syncPill(ctx), back)}${lockedBanner(ctx)}<div class="rj-split"><div>${left}</div><div>${right}</div></div>`;
  }

  // --- Scoring page -------------------------------------------------------------------------------

  // The stretch heading: Stretch n of N, round dots with ✓ / ✕, the checkpoint control, previous / next.
  function roundsHtml(ctx) {
    const { b, s } = ctx;
    const all = M.rounds(b);
    if (!all.length) return "";
    const cur = M.round(b, s);
    const n = all.findIndex((r) => r.id === cur.id);
    const reach = Object.keys(b.controls).find((id) => b.controls[id].checkpoint);
    const ender = M.closesLater(b);
    const status = (r) => {
      const v = !ctx.design && reach ? M.controlValue(s, reach, r.id) : undefined;
      return v === true ? "reached" : v === false ? "not reached" : "";
    };
    const dots = all.map((r, i) => {
      const st = status(r);
      const mark = st === "reached" ? "✓" : st === "not reached" ? "✕" : i + 1;
      const cls = `${i === n ? "is-cur" : ""} ${st === "reached" ? "is-yes" : st === "not reached" ? "is-no" : ""}`;
      return btn(ctx, mark, { a: "round", id: r.id }, `rj-dot ${cls}`, { always: true, aria: `Stretch ${i + 1}${st ? ", checkpoint " + st : ""}${i === n ? ", current" : ""}` });
    }).join("");
    const stuck = !ctx.design && ender && M.controlValue(s, ender, cur.id) === true;
    const tiles = cur.count != null ? `${cur.count} tile${cur.count === 1 ? "" : "s"}` : "";
    const where = M.isLastRound(b, cur) ? "from the last checkpoint" : `to checkpoint ${n + 1}`;
    const sel = `<h2 class="rj-h-round">Stretch ${n + 1} of ${all.length}${ctx.design ? " " + pill("Scoring", "accent") : ""}</h2><div class="rj-rounds" role="group" aria-label="Stretches">${dots}</div><div class="rj-note">${tiles ? `${tiles} ` : ""}${where}</div>
      ${stuck ? `<div class="rj-banner is-bad">The run ended in this stretch. Press End of run.</div>` : ""}
      <div class="rj-row rj-pair">${btn(ctx, "← Previous stretch", { a: "round", id: all[n - 1] ? all[n - 1].id : "" }, "", { always: true, disabled: n === 0 })}${btn(ctx, "Next stretch →", { a: "round", id: all[n + 1] ? all[n + 1].id : "" }, "", { always: true, disabled: n === all.length - 1 || stuck })}</div>`;
    return fixed(ctx, "sc_head", `<div class="rj-card">${sel}</div>`);
  }

  // The card of the tile selected on the map: the elements on it, each a toggle with its numbers.
  function tileCard(ctx) {
    const { b, s } = ctx;
    const sel = s.selected_row;
    if (ctx.design) {
      return fixed(ctx, "sc_tile", `<div class="rj-card"><h3>Selected tile</h3><div class="rj-row rj-between"><span>Blue tile · visits</span>${stepper(ctx, { id: "x", label: "Visits" }, null, 1, { min: 0, max: null }, true)}</div></div>`);
    }
    const rows = sel ? M.chipRows(b).filter((x) => x.row.tile === sel) : [];
    if (!sel || !rows.length) return b.league === "maze" ? `<section class="rj-card rj-tilecard"><h3>Selected tile</h3><p class="rj-note">Tap a tile on the map to see what is on it.</p></section>` : "";
    const [x, y, z] = sel.split(",").map(Number);
    const items = rows.map(({ chip, row }) => {
      const name = M.rowName(b, chip, row);
      const st = M.rowState(b, s, row);
      const f = M.rowFields(b, row);
      const toggle = f.kind === "ticks" || f.tick
        ? btn(ctx, `<span class="rj-box" aria-hidden="true">${st.done ? "✓" : ""}</span> ${esc(name)}`, { a: "row", id: row.id, chip }, `rj-toggle ${st.done ? "is-on" : ""}`, { pressed: st.done })
        : `<div class="rj-label">${esc(name)}</div>`;
      const steps = f.numbers.map((n) => {
        const v = st.values[n.key];
        const act = (d) => ({ a: "row-step", id: row.id, chip, key: n.key, d });
        return `<div class="rj-row rj-between"><span>${esc(n.label)}</span><div class="rj-stepper">${btn(ctx, "−", act(-1), "rj-sq", { disabled: v <= (n.min || 0), aria: `One less: ${n.label}` })}<span class="rj-n" role="status" aria-live="polite" aria-label="${esc(n.label)}: ${v}">${v}</span>${btn(ctx, "+", act(1), "rj-sq", { disabled: n.max != null && v >= n.max, aria: `One more: ${n.label}` })}</div></div>`;
      }).join("");
      return `<div class="rj-tile-row">${toggle}${steps}</div>`;
    }).join("");
    return `<section class="rj-card rj-tilecard"><div class="rj-row rj-between"><h3>Column ${x + 1}, row ${y + 1}${(b.map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}</h3>${btn(ctx, "Close", { a: "select-tile", id: "" }, "rj-link", { always: true })}</div>${items}</section>`;
  }

  function mapRegion(ctx) {
    const lib = J.maps[ctx.b.league];
    const inner = ctx.map && lib ? lib.html(ctx) : `<div class="rj-card rj-nomap"><p>This run has no map.</p></div>`;
    return fixed(ctx, "sc_map", inner, "rj-mapregion");
  }

  function footer(ctx) {
    const { b, s } = ctx;
    const now = ctx.nowMs();
    const done = ended(s);
    const last = ctx.design ? null : (ctx.undoLabel || null);
    const score = s.score || {};
    const shown = score.pending ? "…" : score.value == null ? "–" : score.value;
    const undo = btn(ctx, last ? `↶ Undo: ${esc(last)}` : "↶ Nothing to undo", { a: "undo" }, "rj-main", { disabled: !last || done });
    const tick = btn(ctx, "Tick everything", { a: "tick-all" }, "rj-main", { disabled: !b.perfect || done });
    const foot = `<div class="rj-foot-row">${undo}${btn(ctx, `History${ctx.design ? "" : " · " + ((s.events || []).length)}`, { a: "history" }, "rj-main", { always: true })}${tick}<span class="rj-score" role="status" aria-live="polite" aria-busy="${!!score.pending}"><span class="rj-k">Score so far</span> <b data-score>${esc(ctx.design ? "112" : shown)}</b></span></div>`;
    const end = done
      ? `${pill(`✓ Ended at ${mmss(s.clock.seconds)}`, "ok")}${linkBtn(ctx, "Review and sign →", ctx.run.urls.review, "rj-main rj-fill")}`
      : `${btn(ctx, "End of run", { a: "end" }, "rj-main rj-fill", { disabled: !(s.clock || {}).started_ms && !ctx.design })}<span class="rj-then">then Review and sign →</span>`;
    return `<div class="rj-foot">${fixed(ctx, "sc_foot", foot)}${fixed(ctx, "sc_end", `<div class="rj-foot-row">${end}</div>`)}</div>`;
  }

  function pageScoring(ctx) {
    const { run, b, s } = ctx;
    const now = ctx.nowMs();
    const over = limitReached(b, s, now);
    const side = `${syncPill(ctx)}${fixed(ctx, "sc_clock", clockBlock(ctx, true))}`;
    const back = !ctx.design && run.urls.start ? linkBtn(ctx, "← Start page", run.urls.start, "") : "";
    const panel = `${b.league === "line" ? roundsHtml(ctx) : ""}${tileCard(ctx)}${sectionsHtml(ctx, "scoring")}`;
    const startNote = !(s.clock || {}).started_ms && !ctx.design ? `<div class="rj-banner">The clock is not running. Start it when the team starts.</div>` : "";
    return `${head(ctx, run.team_name, runSub(run), side, back)}${lockedBanner(ctx)}${startNote}${over ? `<div class="rj-banner is-bad">✕ Time is up. Press End of run to record it.</div>` : ""}
      <div class="rj-body">${mapRegion(ctx)}<div class="rj-panel">${panel}</div></div>${footer(ctx)}`;
  }

  J.pages.start = pageStart;
  J.pages.scoring = pageScoring;

  // --- create -------------------------------------------------------------------------------------

  const NATURAL = { land: 1072, port: 816, phone: 438 }; // the screen width plus the frame

  function sampleState(b) {
    const all = M.rounds(b);
    return {
      v: 2, start: { checks: { name: "ok" }, reasons: {} }, clock: {}, inputs: {}, controls: {}, events: [],
      round: all.length ? all[Math.min(1, all.length - 1)].id : null, selected_row: null, floor: 0, sync: { state: "saved" }, score: {}, ui: {},
    };
  }

  function create(rootEl, opts) {
    let bundle = opts.bundle;
    const design = opts.mode === "design";
    let device = opts.device || "land";
    let zoom = "fit";
    let page = (bundle.page || "start");
    let state = design ? sampleState(bundle) : { start: { checks: {} }, clock: {}, inputs: {}, controls: {}, events: [], ui: {}, ...(opts.state || {}) };
    let sel = null;
    let observer = null;

    function ctx() {
      return {
        b: bundle, s: state, design, ro: !design && !!(bundle.run && bundle.run.locked), device, sel, page,
        act: opts.onAction, map: bundle.map || (design ? J.maps.FAKE : null), run: bundle.run || DEMO, nowMs: () => (opts.nowMs ? opts.nowMs() : Date.now()), undoLabel: opts.undoLabel ? opts.undoLabel() : null,
        corrected: M.correctedPaths(state.events), selAttrs, isSel, fixed, btn, linkBtn, pill, esc, mmss, elementHtml, sectionHtml, sectionsHtml, stepper, head, runSub, lockedBanner, syncPill, tagFor,
      };
    }

    const focusKey = (n) => n.dataset.fk || (n.dataset.a ? ["a", n.dataset.a, n.dataset.id, n.dataset.op, n.dataset.k, n.dataset.i, n.dataset.chip, n.dataset.key, n.dataset.d, n.dataset.v].join("|") : n.dataset.in ? "in|" + n.dataset.in : n.dataset.sel ? "sel|" + n.dataset.sel : "");

    function render() {
      const active = rootEl.contains(document.activeElement) ? document.activeElement : null;
      const key = active ? focusKey(active) : "";
      const caret = active && "selectionStart" in active && active.tagName !== "BUTTON" ? [active.selectionStart, active.selectionEnd] : null;
      const y = window.scrollY;
      const picture = rootEl.querySelector(".rj-img"); // kept, so the map does not blink at every tap
      const c = ctx();
      const draw = J.pages[page];
      const html = draw ? draw(c) : "";
      if (design) {
        rootEl.innerHTML = `<div class="rj rj-design"><div class="rj-stage"><div class="rj-dev rj-dev-${device}"><div class="rj-scr rj-page-${page}">${html}</div></div></div></div>`;
        roving();
        fit();
      } else {
        rootEl.innerHTML = `<div class="rj rj-judge"><div class="rj-scr rj-page-${page}">${html}</div></div>`;
      }
      const fresh = rootEl.querySelector(".rj-img");
      if (picture && fresh && picture.src === fresh.src) fresh.replaceWith(picture);
      if (J.afterRender) J.afterRender(rootEl, c);
      if (key) {
        const found = [...rootEl.querySelectorAll("[data-a],[data-in],[data-sel]")].find((n) => focusKey(n) === key && !n.disabled);
        if (found) {
          found.focus({ preventScroll: true });
          if (caret) try { found.setSelectionRange(caret[0], caret[1]); } catch (e) { /* not a text field */ }
        }
      }
      window.scrollTo(0, y);
    }

    // Design: one Tab stop (the chosen region, else the first), arrow keys between the rest.
    function roving() {
      const all = [...rootEl.querySelectorAll("[data-sel]")];
      const keep = all.find((n) => n.classList.contains("is-selected")) || all[0];
      all.forEach((n) => n.setAttribute("tabindex", n === keep ? "0" : "-1"));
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
      const z = full ? 1 : Math.min(1, Math.max(0.2, Math.min((rootEl.clientWidth - 8) / NATURAL[device], byHeight)));
      // Fit centres the frame; the real size starts at the left and scrolls sideways.
      dev.style.left = full ? "0" : "";
      dev.style.transformOrigin = full ? "top left" : "";
      dev.style.transform = full ? "none" : `translateX(-50%) scale(${z})`;
      dev.style.setProperty("--z", z);
      stage.style.overflowX = full ? "auto" : "";
      stage.style.height = `${dev.offsetHeight * z + 28}px`;
    }

    function parseSel(text) {
      const i = text.indexOf(":");
      return { t: text.slice(0, i), id: text.slice(i + 1) };
    }

    function onClick(e) {
      if (design) {
        const n = e.target.closest("[data-sel]");
        if (n && opts.onSelect) { e.preventDefault(); opts.onSelect(parseSel(n.dataset.sel)); }
        return;
      }
      const n = e.target.closest("[data-a]");
      if (!n || n.disabled) return;
      const { a, ...data } = n.dataset;
      if (opts.onAction) opts.onAction({ type: a, ...data });
    }
    function onKey(e) {
      if (!design) return;
      const n = e.target.closest("[data-sel]");
      if (e.key === "Escape" && opts.onSelect) { opts.onSelect(null); return; }
      if (!n) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        if (opts.onSelect) opts.onSelect(parseSel(n.dataset.sel));
      } else if (["ArrowDown", "ArrowRight", "ArrowUp", "ArrowLeft"].includes(e.key)) {
        const all = [...rootEl.querySelectorAll("[data-sel]")];
        const next = all[all.indexOf(n) + (e.key === "ArrowDown" || e.key === "ArrowRight" ? 1 : -1)];
        if (next) {
          e.preventDefault();
          all.forEach((x) => x.setAttribute("tabindex", x === next ? "0" : "-1"));
          next.focus();
        }
      }
    }
    function onInput(e) {
      const n = e.target.closest("[data-in]");
      if (!n || design || !opts.onAction) return;
      opts.onAction({ type: "input", key: n.dataset.in, value: n.type === "checkbox" ? n.checked : n.value, kind: e.type });
    }

    rootEl.addEventListener("click", onClick);
    rootEl.addEventListener("keydown", onKey);
    rootEl.addEventListener("input", onInput);
    rootEl.addEventListener("change", onInput);
    if (design && root.ResizeObserver) {
      observer = new ResizeObserver(() => fit());
      observer.observe(rootEl);
    }

    render();

    return {
      root: rootEl,
      setPage(p) { page = p; render(); },
      setScreen(layout) { bundle = { ...bundle, screen: layout }; render(); },
      setBundle(b) { bundle = b; if (design) state = sampleState(b); render(); },
      setSelection(s) {
        sel = s;
        rootEl.querySelectorAll("[data-sel]").forEach((n) => {
          const on = !!s && n.dataset.sel === `${s.t}:${s.id}`;
          n.classList.toggle("is-selected", on);
          if (n.getAttribute("role") === "button") n.setAttribute("aria-pressed", on);
        });
        roving();
      },
      setState(s) { state = design ? state : s; render(); },
      setDevice(d) { device = d; render(); },
      setZoom(mode) { zoom = mode; render(); },
      refit() { if (design) fit(); },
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

  J.util = { esc, mmss, lateText, elapsed, ended, running, limitReached, dataAttrs };
  J.Renderer = { create, FIXED, REASONS, elementBody, patchSync, checksFor, photoMissing };
})(window);
