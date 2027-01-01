/*
 * The Review and sign page: what was scored in the Scoring page's order with Edit per group, the
 * server's number and its breakdown, the judge's signature, the captain's full-screen step and
 * Submit (spec D13, D115). Registers RCJJudge.pages.review and the fixed tiles "f:rv_list" (what was
 * scored), "f:rv_score" and "f:rv_map" (map_view.js, read only); renderer.js draws the grid and routes the taps.
 *
 * The page has two zones (D134): the scoring zone (as tall as the window when its tiles fit one screen, which is a
 * goal, not a rule; a sticky "Next: sign" button at its bottom) and the signing section under its fold. Signing is
 * not a tile. A list that holds more than its tile makes the tile grow (renderer.js flowGrid): nothing scrolls inside a tile.
 *
 * State it reads: state.score ({value, pending}), state.result (the preview: {breakdown}),
 * state.signatures ({judge, captain}, as the server gives them), state.ui (edit groups, the
 * typed fields, capOpen, capLeft) and RCJJudge.pads (signature pads, signature_pad.js).
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = J.Model;

  const num = (v) => {
    if (v && typeof v === "object" && "n" in v) {
      const x = v.n / v.d;
      return String(Math.round(x * 1000) / 1000);
    }
    return String(v);
  };


  function valueText(ctx, el, r) {
    const { b, s } = ctx;
    if (ctx.design) return el.kind === "counter" ? "0" : el.kind === "list" ? "None" : "✕ No";
    if (!el.link) return "Not linked";
    const v = M.elementValue(b, s, el, r);
    switch (el.kind) {
      case "counter": {
        const fx = M.controlEffect(b, s, el, r);
        if (fx && fx.set != null) {
          const control = fx.by ? M.control(b, fx.by) : null;
          return `${fx.set} · set by ${!control ? "a rule" : control.checkpoint ? "the checkpoint" : `“${control.label}”`}`;
        }
        if (fx && fx.atLeast != null) {
          const shown = Math.max(v + fx.add, fx.atLeast);
          return shown > v + fx.add ? `${shown} · at least ${fx.atLeast}` : String(shown);
        }
        return fx && fx.add ? `${v} + ${fx.add}` : String(v);
      }
      case "checkbox": return v === true ? "✓ Yes" : "✕ No";
      case "yesno": {
        if (v === undefined) return "Not answered";
        return v === true ? "✓ Yes" : "✕ No";
      }
      case "list": return v.length ? v.map((row) => M.optionLabel(b, el, row[M.listChoice(b, el).key])).join(", ") : "None";
      default: return "";
    }
  }

  const corrected = (ctx, path) => {
    if (!path) return false;
    const key = path.join("/");
    for (const p of ctx.corrected) if (p === key || p.startsWith(key + "/")) return true;
    return false;
  };
  const badge = (on) => (on ? `<span class="rj-corr">Corrected in review</span>` : "");

  // One group (a card with Edit): `items` is html; `edit` the group's id for the Edit button.
  // A card with one line of content (a block with one entry, the Time) is one line: title, value, Edit.
  function group(ctx, id, title, items, can) {
    const open = !!can && !!(ctx.s.ui && ctx.s.ui.edit && ctx.s.ui.edit[id]);
    const btn = ctx.design ? ctx.btn(ctx, "Edit", {}, "rj-secondary") : ctx.btn(ctx, open ? "✓ Done" : "Edit", { a: "edit", id }, "rj-secondary", { disabled: !can });
    return { html: `<div class="rj-card rj-grp${id.startsWith("blk:") ? " rj-blk" : ""}"><h3><span>${ctx.esc(title)}</span>${btn}</h3>${items(open)}</div>` };
  }

  // The questions kept per tile that were answered (or corrected here) on `tile`: the map rows do not show them.
  function tileAsks(ctx, tile, open) {
    const { b, s } = ctx;
    const r = { id: tile, tile: true };
    const [x, y, z] = tile.split(",").map(Number);
    const where = `column ${x + 1}, row ${y + 1}${(ctx.map.floors || 1) > 1 ? `, floor ${z + 1}` : ""}`;
    const asked = new Set();
    return b.screen.blocks.map((el) => {
      const id = (el.link || {}).control;
      if (!id || asked.has(id) || (b.controls[id] || {}).per !== "tile") return "";
      const path = M.elementPath(b, el, r);
      if (M.get(s, path) == null && !corrected(ctx, path)) return "";
      asked.add(id);
      const name = `<span class="rj-item-t">${ctx.esc(`${el.label} · ${where}`)} ${badge(corrected(ctx, path))}</span>`;
      const body = open ? J.blocks.elementBody(ctx, el, r) : "";
      return body ? `<div class="rj-item">${name}</div><div class="rj-el">${body}</div>` : `<div class="rj-item">${name}<b>${ctx.esc(valueText(ctx, el, r))}</b></div>`;
    }).join("");
  }

  function mapGroup(ctx) {
    const { b, s } = ctx;
    if (ctx.design) {
      const rows = M.mapRows(b);
      return group(ctx, "map", "On the map", () => `<div class="rj-items">${rows.map((row, i) => `<div class="rj-item"><span class="rj-item-t">${ctx.esc(M.rowName(b, row))}</span><b>${i % 2 ? "✕ none" : "✓ ×1"}</b></div>`).join("") || `<p class="rj-note">Nothing placed on a map yet.</p>`}</div>`, true);
    }
    const rows = M.mapRows(b);
    const answered = Object.keys(b.controls).filter((id) => b.controls[id].per === "tile").flatMap((id) => Object.keys((s.controls || {})[id] || {}));
    // Each tile's answers follow its last row; a tile with answers only comes after the rows.
    const lastRow = new Map(rows.map((row, i) => [row.tile, i]));
    const loose = [...new Set(answered)].filter((tile) => !lastRow.has(tile));
    if (!rows.length && !loose.some((tile) => tileAsks(ctx, tile, false))) return null;
    return group(ctx, "map", "On the map", (open) => `${open ? `<p class="rj-note">Tap an item to change it.</p>` : ""}<div class="rj-items">${rows.map((row, i) => {
      const asks = lastRow.get(row.tile) === i ? tileAsks(ctx, row.tile, open) : "";
      const st = M.rowState(b, s, row);
      const f = M.rowFields(b, row);
      const name = M.rowName(b, row);
      const extra = f.numbers.map((n) => `${n.label.toLowerCase()} ${st.values[n.key]}`).join(", ");
      const text = `${st.done ? "✓" : "✕"} ${st.done ? "scored" : "not scored"}${extra ? " · " + extra : ""}`;
      const mark = badge(corrected(ctx, ["inputs", row.input, row.id]));
      if (!open) return `<div class="rj-item"><span class="rj-item-t">${ctx.esc(name)} ${mark}</span><b>${ctx.esc(text)}</b></div>${asks}`;
      const toggle = f.kind === "ticks" || f.tick ? ctx.btn(ctx, `<span class="rj-box" aria-hidden="true">${st.done ? "✓" : ""}</span> ${ctx.esc(name)}`, { a: "row", id: row.id }, `rj-toggle ${st.done ? "is-on" : ""}`, { pressed: st.done }) : `<span>${ctx.esc(name)}</span>`;
      const steps = f.numbers.map((n) => `<span class="rj-stepper">${ctx.btn(ctx, "−", { a: "row-step", id: row.id, key: n.key, d: -1 }, "rj-sq", { aria: `One less: ${n.label}`, disabled: st.values[n.key] <= st.bounds[n.key].min })}<span class="rj-n" aria-label="${ctx.esc(n.label)}: ${st.values[n.key]}">${st.values[n.key]}</span>${ctx.btn(ctx, "+", { a: "row-step", id: row.id, key: n.key, d: 1 }, "rj-sq", { aria: `One more: ${n.label}`, disabled: st.bounds[n.key].max != null && st.values[n.key] >= st.bounds[n.key].max })}</span>`).join("");
      return `<div class="rj-item">${toggle}${steps}${mark}</div>${asks}`;
    }).join("")}${loose.map((tile) => tileAsks(ctx, tile, open)).join("")}</div>`, !locked(ctx));
  }

  // The entries of the Scoring page's tiles, in the order of its landscape arrangement: one card per
  // group (its members, per stretch where they are asked per stretch) or per block.
  // The stretches Review lists the block for. One a flow keeps hidden is left out, unless something was entered
  // while it showed: that still scores, so it is listed, read only.
  // `gone(r)`: no switch draws the block's group on stretch `r` (null: on any), so only what was entered is listed.
  // `listed`: the paths a shown block lists; two blocks can fill one (LoP on the run's stretches and in the zone),
  // so a hidden entry of such a path is left out.
  function entries(ctx, el, only, gone, listed) {
    const { b, s } = ctx;
    const rounds = !ctx.design && M.perRound(b, el) ? only || M.rounds(b) : [null];
    return rounds.map((r) => {
      const hidden = !ctx.design && ((gone && gone(r)) || J.Flow.blockState(b, s, el.id, J.Flow.cursor(b, s, r ? { round: r } : {})).hidden);
      const path = ctx.design ? null : M.elementPath(b, el, r);
      const twice = hidden && (!path || M.get(s, path) == null || (listed && listed.has(path.join("/"))));
      return twice ? null : { r, hidden, path };
    }).filter(Boolean);
  }

  function blockItems(ctx, els, open, only, gone, listed) {
    const { b, s } = ctx;
    return `<div class="rj-items">${els.map((el) => entries(ctx, el, only, gone, listed).map(({ r, hidden }) => {
      const c2 = r ? { ...ctx, s: { ...s, round: r.id } } : ctx;
      const name = `${el.label}${r ? ` · stretch ${M.roundNumber(b, r)}` : ""}`;
      const mark = badge(!ctx.design && corrected(ctx, M.elementPath(b, el, r)));
      if (open && !hidden && !ctx.design) return `<div class="rj-item"><span class="rj-item-t"><b>${ctx.esc(name)}</b> ${mark}</span></div><div class="rj-el">${J.blocks.elementBody(c2, el, r)}</div>`;
      return `<div class="rj-item"><span class="rj-item-t"><span class="rj-nm">${ctx.esc(name)}</span> ${mark}</span><b>${ctx.esc(valueText(c2, el, r))}</b></div>`;
    }).join("")).join("")}</div>`;
  }

  function tileGroups(ctx) {
    const { b } = ctx;
    // Every block or group placed on Scoring for any device, landscape order first.
    const all = (b.screen.layouts || {}).scoring || {};
    const seen = new Set();
    const placed = ["land", "port", "phone"].flatMap((d) => (all[d] || []).slice().sort((p, q) => p.y - q.y || p.x - q.x))
      .filter((t) => !seen.has(t.ref) && seen.add(t.ref));
    const cards = []; // { id, label, els, only, gone }, drawn once every shown path is known
    const listed = new Set(); // switched-in groups: one card, whichever places they can take
    placed.forEach((t) => {
      const [kind, id] = [t.ref.slice(0, 1), t.ref.slice(2)];
      if (kind === "g") {
        const g = M.group(b, id);
        // Only what the judge was asked: not a group the flows never show, nor the blocks of a tile's list
        // that fill the tile's own row (they are on the map). A run-wide entry in such a group is listed here.
        const repeat = g ? J.Flow.repeatOf(b, g) : "once";
        const runWide = (e) => { const l = e.link || {}; return !!l.input && !l.field; };
        const els = g && repeat !== "never" ? g.members.map((m) => M.block(b, m)).filter((e) => e && e.kind !== "text" && e.kind !== "button" && (repeat !== "tile" || runWide(e))) : [];
        const shown = els.length && !ctx.design ? J.Flow.roundsShown(b, ctx.s, g) : null;
        const only = shown && shown.length < M.rounds(b).length ? shown : null;
        // What the switches on map and run facts draw in this tile, stretch by stretch (null: true on every one).
        const F = J.Flow;
        const drawnOn = (r, is) => (r ? [r] : only || M.rounds(b).length ? only || M.rounds(b) : [null])
          .some((x) => is(F.stateGroup(b, ctx.s, id, F.cursor(b, ctx.s, x ? { round: x } : {}))));
        const away = !ctx.design && g ? (r) => !drawnOn(r, (at) => at === id) : null;
        if (els.length) cards.push({ id: `grp:${id}`, label: g.label, els, only, gone: away });
        // the groups a switch draws in this one's place: their entries score too
        const drawn = Object.values((ctx.s.flow || {}).switched || {});
        const unplaced = J.Flow.placedGroups(b);
        J.Flow.sharers(b, id).filter((other) => repeat !== "never" && repeat !== "tile" && !unplaced.has(other) && !listed.has(other)).forEach((other) => {
          listed.add(other);
          const alt = M.group(b, other);
          const inside = alt.members.map((m) => M.block(b, m)).filter((e) => e && e.kind !== "text" && e.kind !== "button");
          const gone = (r) => !drawn.includes(other) && !drawnOn(r, (at) => at === other);
          cards.push({ id: `grp:${other}`, label: alt.label, els: inside, only, gone });
        });
      } else if (kind === "b") {
        const el = M.block(b, id);
        if (el && el.kind !== "text" && el.kind !== "button") cards.push({ id: `blk:${id}`, label: el.label, els: [el], only: false });
      }
    });
    const shownPaths = new Set();
    cards.forEach((c) => c.els.forEach((el) => entries(ctx, el, c.only, c.gone).forEach((e) => { if (!e.hidden && e.path) shownPaths.add(e.path.join("/")); })));
    return cards
      .filter((c) => c.els.some((el) => entries(ctx, el, c.only, c.gone, shownPaths).length))
      .map((c) => group(ctx, c.id, c.label, (open) => blockItems(ctx, c.els, open, c.only, c.gone, shownPaths), !locked(ctx)));
  }

  function timeGroup(ctx) {
    const { b, s } = ctx;
    // The log may hold no time (a No show, a typed score that stands): the result does.
    // a typed score with no time reads 0 on the run
    const secs = ctx.design ? 252 : (s.clock || {}).seconds ?? ((s.result || {}).time_seconds || null);
    return group(ctx, "time", "Time", (open) => {
      const mark = badge(corrected(ctx, ["clock", "seconds"]));
      if (open && !ctx.design) return `<div class="rj-row"><input type="text" class="rj-input rj-time-in" data-in="time" data-fk="time" value="${ctx.mmss(secs || 0)}" inputmode="numeric" aria-label="Run time, mm:ss"><span class="rj-note">mm:ss${b.limit != null ? `, at most ${ctx.mmss(b.limit)}` : ""}</span> ${mark}</div>`;
      return `<div class="rj-items"><div class="rj-item"><span class="rj-item-t">${secs == null ? `<span class="rj-note">Not recorded</span>` : `<span class="rj-time">${ctx.mmss(secs)}</span>`}${b.limit != null ? `<span class="rj-note">of ${ctx.mmss(b.limit)}</span>` : ""} ${mark}</span></div></div>`;
    }, !locked(ctx));
  }

  const sig = (ctx, role) => ((ctx.s.signatures || ctx.run.signatures || {})[role]) || null;
  const locked = (ctx) => !!ctx.run.locked || !!sig(ctx, "captain");

  // The big number: "…" while the server checks, a dash when it could not (an earlier answer is no
  // longer what the run scores, and the captain must not read it as final).
  const scoreText = (sc) => (sc.pending ? "…" : sc.error || sc.value == null ? "–" : sc.value);

  // Why the check failed, with the way to ask again. Works on a locked run too.
  const scoreFailed = (ctx, sc) => (sc.error
    ? `<div class="rj-banner is-bad" role="alert"><div>${ctx.esc(sc.error)}</div><div class="rj-gap">${ctx.btn(ctx, "Check again", { a: "rescore" }, "rj-main", { always: true })}</div></div>`
    : "");

  // A run scored by hand: the server says when what is on the page no longer scores what is stored.
  const storedNote = (ctx, sc) => (!sc.pending && !sc.error && sc.stored != null
    ? `<div class="rj-banner" role="status">Stored score: ${ctx.esc(sc.stored)}. Submit replaces it with ${ctx.esc(sc.value)}.</div>`
    : "");

  function scoreCard(ctx) {
    const sc = ctx.s.score || {};
    const rows = ctx.design
      ? [["Showed up", "5"], ["Points from elements", "40"], ["Stretch points", "45"], ["Score before the multiplier", "90"], ["Evacuation multiplier", "× 2.744"]]
      : ((ctx.s.result || {}).breakdown || []).map((x) => [x.label, num(x.value)]);
    const value = ctx.design ? "112" : scoreText(sc);
    const lines = (list) => `<table class="rj-lines">${list.map(([k, v]) => `<tr><td>${ctx.esc(k)}</td><td>${ctx.esc(v)}</td></tr>`).join("")}</table>`;
    const table = !rows.length ? "" : lines(rows); // the displayed scores, in the order they add up; the tile scrolls when they do not fit
    // A locked run shows what was stored for it: nothing is calculated again.
    const head = sc.error ? "The server could not check this score" : sc.pending ? "Checking with the server…" : ctx.run && ctx.run.locked ? "Stored result" : "Checked by the server ✓";
    return `<div class="rj-card rj-scorecard"><div class="rj-scorehead"><div class="rj-big${sc.pending ? " is-pending" : ""}" role="status" aria-live="polite" aria-busy="${!!sc.pending}" data-score>${ctx.esc(value)}</div><div><div class="rj-k">points</div><div class="rj-k">${head}</div></div></div>${scoreFailed(ctx, sc)}${storedNote(ctx, sc)}${table}</div>`;
  }

  // The drawn signature or the typed name of a pad, with the fallback switch.
  function padBlock(ctx, role, typedKey, textKey) {
    const ui = ctx.s.ui || {};
    if (ctx.design) return `<div class="rj-pad rj-pad-none">Signature pad</div>`;
    if (ui[typedKey]) {
      return `<div class="rj-typed" aria-live="polite">${ctx.esc(ui[textKey] || "") || `<span class="rj-note">Type the name below</span>`}</div><input type="text" class="rj-input" data-in="${textKey}" data-fk="${textKey}" value="${ctx.esc(ui[textKey] || "")}" placeholder="Type the name" aria-label="Typed signature" style="margin-top:8px">${ctx.btn(ctx, "Draw the signature instead", { a: "typed", role, v: 0 }, "rj-link rj-secondary")}`;
    }
    return `<canvas class="rj-pad${role === "captain" ? " is-big" : ""}" data-pad="${role}" aria-label="Signature pad. Draw the signature with a finger or a pen."></canvas><div class="rj-row">${ctx.btn(ctx, "Clear", { a: "pad-clear", role }, "")}${ctx.btn(ctx, "Type the name instead", { a: "typed", role, v: 1 }, "rj-link rj-secondary")}</div>`;
  }

  const signedLine = (ctx, role) => {
    const x = sig(ctx, role);
    const img = x.image_url ? `<img class="rj-sigimg" src="${ctx.esc(x.image_url)}" alt="Signature of ${ctx.esc(x.name)}">` : x.typed ? `<div class="rj-typed">${ctx.esc(x.name)}</div>` : "";
    return img;
  };

  // Whether each sign button is on; app.js asks too while the keyboard composes and nothing is redrawn.
  const freshScore = (sc) => sc.value != null && !sc.pending && !sc.error; // not an earlier answer
  J.canSign = {
    "sign-judge": (s) => {
      const ui = s.ui || {};
      return !!(ui.judgeName || "").trim() && (ui.judgeTyped ? !!(ui.judgeTypedText || "").trim() : !!ui.judgeDrawn);
    },
    "captain-sign": (s) => {
      const ui = s.ui || {};
      if (!freshScore(s.score || {}) || !(ui.capName || "").trim()) return false;
      if (ui.capCannot) return !!(ui.capReason || "").trim();
      return ui.capAgrees != null && (ui.capAgrees !== false || !!(ui.capComment || "").trim())
        && (ui.capTyped ? !!(ui.capTypedText || "").trim() : !!ui.capDrawn);
    },
  };

  const judgeStep = (ctx) => {
    const ui = ctx.s.ui || {};
    const done = sig(ctx, "judge");
    if (done) return `<div class="rj-card"><h3>1. Judge signature ${ctx.pill("✓ Signed", "ok")}</h3><p>${ctx.esc(done.name)}</p>${signedLine(ctx, "judge")}</div>`;
    const ok = J.canSign["sign-judge"](ctx.s);
    return `<div class="rj-card"><h3>1. Judge signature</h3><div class="rj-label">Your name</div><input type="text" class="rj-input" data-in="judgeName" data-fk="judgeName" value="${ctx.esc(ui.judgeName || "")}" autocomplete="name">
      <div class="rj-label" style="margin-top:12px">Your signature</div>${padBlock(ctx, "judge", "judgeTyped", "judgeTypedText")}<div class="rj-gap">${ctx.btn(ctx, "Sign", { a: "sign-judge" }, "rj-main rj-fill rj-wide", { disabled: !ok })}</div></div>`;
  };

  const captainSummary = (ctx) => {
    const x = sig(ctx, "captain");
    if (!x) return `<p class="rj-note">Not done yet.</p>`;
    const line = x.cannot_sign_reason ? `Captain could not sign: ${ctx.esc(x.cannot_sign_reason)}` : `${x.agrees ? "✓ Agrees" : "✕ Does not agree"} · signed by ${ctx.esc(x.name)}`;
    return `<p>${line}</p>${x.comment ? `<p class="rj-note">“${ctx.esc(x.comment)}”</p>` : ""}${signedLine(ctx, "captain")}`;
  };

  function submitHint(ctx) {
    const m = [];
    if (!sig(ctx, "judge")) m.push("sign as the judge");
    if (!sig(ctx, "captain")) m.push("get the captain's answer");
    return m.length ? `To submit: ${m.join(", ")}.` : "Submit locks the run. Only the committee or an organizer can reopen it.";
  }

  function signCard(ctx) {
    if (ctx.design) return `<div class="rj-card"><h3>Signatures</h3><div class="rj-pad rj-pad-none">Judge signs here</div><div class="rj-gap">${ctx.btn(ctx, "Hand the tablet to the captain →", {}, "rj-main rj-fill rj-wide")}</div></div>`;
    if (ctx.run.locked) {
      return `<div class="rj-card"><h3>Signatures ${ctx.run.disputed ? ctx.pill("⚠ Disputed", "danger") : ""}</h3>${sig(ctx, "judge") ? `<p>Judge: ${ctx.esc(sig(ctx, "judge").name)}</p>` : ""}${captainSummary(ctx)}</div>`;
    }
    const cap = sig(ctx, "captain");
    const capStep = `<div class="rj-card"><h3>2. Captain ${cap ? ctx.pill("✓ Done", "ok") : ""}</h3>${captainSummary(ctx)}${cap ? `<div class="rj-gap">${ctx.btn(ctx, "Remove captain's signature", { a: "unsign-captain" }, "rj-wide")}</div>` : `<div class="rj-gap">${ctx.btn(ctx, "Hand the tablet to the captain →", { a: "captain-open" }, "rj-main rj-fill rj-wide", { disabled: !sig(ctx, "judge") })}</div>`}</div>`;
    const ready = sig(ctx, "judge") && cap;
    return `${judgeStep(ctx)}${capStep}<div class="rj-card">${ctx.btn(ctx, "Submit run", { a: "submit" }, "rj-main rj-fill rj-wide", { disabled: !ready })}<p class="rj-note" id="gate">${ctx.esc(submitHint(ctx))}</p></div>`;
  }

  // The captain reads the map too, where this device's Review page has the Map tile.
  const captainMap = (ctx) => (((ctx.b.screen.layouts.review || {})[ctx.device] || []).some((t) => t.ref === "f:rv_map")
    ? `<div class="rj-card">${J.maps.view(ctx, true)}</div>` : "");

  // The captain's own screen: score, plain lines, the answer, a pad of at least 220 px.
  function captainView(ctx) {
    const ui = ctx.s.ui || {};
    const sc = ctx.s.score || {};
    const scored = freshScore(sc);
    const lines = scored ? ((ctx.s.result || {}).breakdown || []).map((x) => `<li>${ctx.esc(x.label)}: ${ctx.esc(num(x.value))}</li>`).join("") : "";
    const left = Math.max(0, Math.ceil(ui.capLeft == null ? 60 : ui.capLeft));
    const agrees = ui.capAgrees;
    const needComment = agrees === false;
    const cannot = !!ui.capCannot;
    const ok = J.canSign["captain-sign"](ctx.s);
    const answer = `<h3>Does the team agree with the score?</h3><div class="rj-yn">${ctx.btn(ctx, "✓ I agree", { a: "cap-agree", v: 1 }, "rj-main is-yes", { pressed: agrees === true })}${ctx.btn(ctx, "✕ I do not agree", { a: "cap-agree", v: 0 }, "rj-main is-no", { pressed: agrees === false })}</div>
      <div class="rj-label" style="margin-top:12px">Comment ${needComment ? `<span class="rj-req">required</span>` : `<span class="rj-note">optional</span>`}</div><textarea class="rj-area" data-in="capComment" data-fk="capComment" aria-label="Comment">${ctx.esc(ui.capComment || "")}</textarea>
      <label class="rj-check"><input type="checkbox" data-in="capCannot" data-fk="capCannot"${cannot ? " checked" : ""}> Captain cannot sign</label>`;
    const nameField = `<div class="rj-label">${cannot ? "Name of the person speaking for the team" : "Captain's name"}</div><input type="text" class="rj-input" data-in="capName" data-fk="capName" value="${ctx.esc(ui.capName || "")}" autocomplete="off">`;
    const sign = cannot
      ? `${nameField}<div class="rj-label" style="margin-top:12px">Reason</div><input type="text" class="rj-input" data-in="capReason" data-fk="capReason" value="${ctx.esc(ui.capReason || "")}" placeholder="Why can the captain not sign?">`
      : `${nameField}<div class="rj-label" style="margin-top:12px">Captain's signature</div>${padBlock(ctx, "captain", "capTyped", "capTypedText")}`;
    return `<div class="rj-cap" role="dialog" aria-modal="true" aria-label="Captain: read the score and sign"><div class="rj-cap-in"><div class="rj-k">${ctx.esc(ctx.run.team_name)} · ${ctx.esc(ctx.run.round || "")}</div><div class="rj-big${sc.pending ? " is-pending" : ""}" role="status" aria-busy="${!!sc.pending}" data-score>${ctx.esc(scoreText(sc))}</div><div class="rj-k">${sc.pending ? "Checking the score…" : "points"}</div>${scoreFailed(ctx, sc)}${storedNote(ctx, sc)}${lines ? `<ol>${lines}</ol>` : ""}
${captainMap(ctx)}
      <div class="rj-banner${left ? "" : " is-bad"}">${left ? `You have 1 minute to read this and sign. <span data-cap>${left}</span> s left` : "Time is up. Hand the tablet back to the judge."}</div>
      <div class="rj-card">${answer}</div><div class="rj-card">${sign}</div>${ctx.btn(ctx, "Done · hand the tablet back", { a: "captain-sign" }, "rj-main rj-fill rj-wide", { disabled: !ok })}${ctx.btn(ctx, "Cancel", { a: "captain-close" }, "rj-link rj-secondary")}</div></div>`;
  }

  J.tiles["f:rv_list"] = (ctx) => `<div class="rj-cols">${[mapGroup(ctx), ...tileGroups(ctx), timeGroup(ctx)].filter(Boolean).map((g) => g.html).join("")}</div>`;
  J.tiles["f:rv_score"] = (ctx) => scoreCard(ctx);
  J.tiles["f:rv_map"] = (ctx) => J.maps.view(ctx, true);

  // Signing is the section under the fold, never a tile (D134). In the designer the fold is drawn as a line
  // and the section as a locked card, so the organizer sees where the scoring zone ends.
  function pageReview(ctx) {
    const { run } = ctx;
    const cap = !ctx.design && sig(ctx, "captain") && !run.locked
      ? `<div class="rj-banner">The captain's signature is on this run, so editing is off. ${ctx.btn(ctx, "Remove captain's signature", { a: "unsign-captain" }, "rj-link rj-secondary")}</div>` : "";
    const back = !ctx.design && !ctx.frame && (run.locked ? run.urls.schedule : run.urls.scoring)
      ? ctx.linkBtn(ctx, run.locked ? "← My schedule" : "← Scoring page", run.locked ? run.urls.schedule : run.urls.scoring, "") : "";
    const open = !ctx.design && ctx.s.ui && ctx.s.ui.capOpen && !run.locked;
    const next = ctx.design ? `<div class="rj-fold" role="separator"><span>Fold: Next: sign → sits here, signing is always below</span></div>` : `<div class="rj-next">${ctx.btn(ctx, run.locked ? "Signatures ↓" : "Next: sign →", { a: "sign-next" }, "rj-main rj-fill", { always: true })}</div>`;
    const prev = ctx.design ? "" : `<div class="rj-sign-up">${ctx.btn(ctx, "↑ Scoring", { a: "sign-prev" }, "rj-link rj-secondary", { always: true })}</div>`;
    return `<div class="rj-zone rj-zone-score" role="region" tabindex="-1" aria-label="Scoring">${ctx.screen(`${ctx.head("Review and sign", `${run.team_name} · ${ctx.runSub(run)}`, ctx.syncPill(ctx), back)}${ctx.lockedBanner(ctx)}${cap}${ctx.grid(ctx)}`)}${next}</div><section class="rj-zone rj-zone-sign${ctx.design ? " is-locked" : ""}" id="rj-sign" tabindex="-1" aria-label="Signing">${prev}${signCard(ctx)}</section>${open ? captainView(ctx) : ""}`;
  }

  // Signature pads are canvases: mounted after every draw, strokes live in RCJJudge.pads.
  const previous = J.afterRender;
  J.afterRender = (rootEl, ctx) => {
    if (previous) previous(rootEl, ctx);
    if (!J.pads || !J.SignaturePad) return;
    rootEl.querySelectorAll("canvas[data-pad]").forEach((canvas) => {
      const role = canvas.dataset.pad;
      J.SignaturePad.mount(canvas, J.pads[role], () => ctx.act && ctx.act({ type: "pad", role }));
    });
  };

  J.pages.review = pageReview;
})(window);
