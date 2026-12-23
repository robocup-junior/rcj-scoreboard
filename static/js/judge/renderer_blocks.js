/*
 * The body of a block tile ("b:<id>": a checkbox, counter, Yes/No question, list or text) and of a
 * group tile ("g:<id>": under the heading, its members in a wrapping row from the top left, each at its
 * natural size: side by side in a wide tile, stacked in a narrow one). Registers RCJJudge.blocks;
 * renderer.js draws the tiles and routes the taps (a block's tap is { a: "el", id: <block id>, op,
 * round }, see Model.tap).
 *
 * A block always acts on the stretch the judge is on (state.round); a run-wide block ignores it.
 * Design mode draws sample values and no taps.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = J.Model;
  const U = J.util;
  const { esc, btn, pill } = U;


  // Sample values for the designer's preview.
  function sampleValue(el) {
    return el.kind === "counter" ? 1 : el.kind === "list" ? [{ _s: 1 }, { _s: 1 }, { _s: 2 }] : undefined;
  }
  const value = (ctx, el, r) => (ctx.design ? sampleValue(el) : M.elementValue(ctx.b, ctx.s, el, r));
  // The tap of a block: a stretch row is { round }, a tile row ({ id, tile: true }) is { tile }.
  const act = (el, r, op) => (r && r.tile ? { a: "el", id: el.id, op, tile: r.id } : { a: "el", id: el.id, op, round: r ? r.id : "" });

  // After No on a round control: what happened, if the rules have a control that asks it (answers "robot moved
  // on" or "the run ended here" for the stretch `r`). `named` adds the stretch's number to the question.
  function followUp(ctx, el, r, named) {
    const b = ctx.b;
    const ender = M.closesLater(b);
    const id = (el.link || {}).control;
    if (!ender || !id || id === ender || ctx.design || !r || b.controls[id].per !== "round") return "";
    if (M.controlValue(ctx.s, id, M.controlRow(b, id, r)) !== false) return "";
    const how = M.controlValue(ctx.s, ender, M.controlRow(b, ender, r));
    const ask = (value) => ({ a: "ended", round: r.id, how: value });
    const last = M.isLastRound(b, r);
    const who = named ? `Stretch ${M.roundNumber(b, r)}: the` : "The";
    return `<div class="rj-label rj-gap">${who} checkpoint was not reached. What happened?</div><div class="rj-col">${last ? "" : btn(ctx, `${how === false ? "✓ " : ""}Robot moved on to the next checkpoint`, ask("moved"), "rj-main rj-wide", { pressed: how === false })}${btn(ctx, `${how === true ? "✓ " : ""}The run ended here`, ask("ended"), "rj-main rj-wide", { pressed: how === true })}</div>`;
  }

  // Yes/No; after No the question of the "run ended here" control, if the rules have one.
  function yesnoBody(ctx, el, r, linked) {
    const b = ctx.b;
    const path = linked ? M.elementPath(b, el, r) : null;
    const v = ctx.design ? undefined : path ? M.get(ctx.s, path) : undefined;
    if (el.enter === "checkbox") {
      return `<div class="rj-yn">${btn(ctx, `<span class="rj-box" aria-hidden="true">${v === true ? "✓" : ""}</span> ${esc(el.label)}`, act(el, r, "toggle"), `rj-toggle ${v === true ? "is-on" : ""}`, { pressed: v === true, disabled: !linked })}</div>`;
    }
    // Two icon buttons: a pressed one is filled (a shape as well as a colour). The checkpoint question
    // says what Yes and No mean; any other question just says Yes and No, inside the labelled group.
    const reached = (el.link || {}).control === "reached";
    const yes = reached ? "Yes, reached" : "Yes", no = reached ? "No, not reached" : "No";
    const pick = (text, op, on, cls, name) => btn(ctx, text, act(el, r, op), `rj-icon ${cls} ${on ? "is-pressed" : ""}`, { pressed: on, disabled: !linked, aria: name, title: name });
    let html = `<div class="rj-ask" role="group" aria-label="${esc(el.label)}"><div class="rj-label">${esc(el.label)}</div><div class="rj-yn rj-yn-icons">${pick("✓", "yes", v === true, "is-yes", yes)}${pick("✕", "no", v === false, "is-no", no)}</div></div>`;
    html += followUp(ctx, el, r, false);
    // A flow that advanced after a No has moved on: the question about that stretch stays, with its number,
    // until the judge's next tap.
    const closed = (ctx.s.ui || {}).closed;
    if (closed && (!r || r.id !== closed)) html += followUp(ctx, el, M.rounds(b).find((x) => x.id === closed), true);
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
        return `<li><span><b>${i + 1}.</b> ${esc(word)}</span>${btn(ctx, "✕", { a: "el", id: el.id, op: `remove:${i}`, round: "" }, "rj-x", { aria: `Remove ${word} ${i + 1}`, title: `Remove ${word} ${i + 1}`, disabled: !linked })}</li>`;
      })
      .join("");
    return `<div class="rj-ask"><div class="rj-label">${esc(el.label)}</div><div class="rj-plus">${buttons}</div></div><ol class="rj-list">${items || `<li class="rj-note">None yet.</li>`}</ol>`;
  }

  function counterBody(ctx, el, r, linked) {
    const b = ctx.b;
    const n = value(ctx, el, r);
    const fx = ctx.design ? null : M.controlEffect(b, ctx.s, el, r);
    const bounds = ctx.design ? { min: 0, max: null } : M.bounds(b, el, r);
    const step = (shown, bnd, on) => U.stepper(ctx, el.label, shown, bnd, (op) => act(el, r, op), on);
    const clear = () => btn(ctx, "Clear the answer", { a: "clear-answer", id: fx.by, round: r.id }, "rj-link rj-secondary");
    // The label and the − n + share one row; a note goes under it.
    const line = (shown, bnd, on) => `<div class="rj-ask"><div class="rj-label">${esc(el.label)}</div>${step(shown, bnd, on)}</div>`;
    if (fx && fx.set != null) {
      return `${line(fx.set, bounds, false)}<div class="rj-note">Set to ${fx.set} because the checkpoint was not reached. Switch back to Yes or clear it to change. ${clear()}</div>`;
    }
    if (fx && fx.atLeast != null) {
      const shown = M.resolveEntry({ ...fx, set: null }, n, bounds);
      const floor = shown <= fx.atLeast;
      return `${line(shown, { min: floor ? shown : bounds.min, max: bounds.max }, linked)}<div class="rj-note">${floor ? `At least ${fx.atLeast} because the checkpoint was not reached.` : `${shown} is more than the ${fx.atLeast} the checkpoint answer asks for.`} ${clear()}</div>`;
    }
    // Closed by an answer and nothing raises or sets the number: it is final, unless the judge went back to this
    // stretch from the strip to correct it. (A No also closes the stretch, but the at-least rule above says what it scores.)
    const wentBack = r && !r.tile && r.id !== (M.round(b, ctx.s) || {}).id;
    if (fx && fx.done && !fx.add && !wentBack) {
      // The note says what closed the stretch: the answer of the control the advance listened to.
      const how = fx.by ? M.controlValue(ctx.s, fx.by, M.controlRow(b, fx.by, r)) : undefined;
      const word = how === true ? "Final: the checkpoint was reached" : how === false ? "Stretch closed: the checkpoint was not reached" : "Stretch closed";
      return `${line(n, bounds, false)}<div class="rj-note">${word}. Clear the answer to change it. ${clear()}</div>`;
    }
    const plus = fx && fx.add ? `<div class="rj-note">+${fx.add} from the checkpoint answer</div>` : "";
    return `${line(n, bounds, linked)}${plus}`;
  }

  // The body of one block for stretch `r` (the current one unless the caller says otherwise).
  function elementBody(ctx, el, r) {
    const b = ctx.b;
    if (r === undefined) r = M.round(b, ctx.s);
    const F = J.Flow;
    // What the flows say of this block now: hidden (not drawn; the designer draws it as a ghost), disabled.
    const c = F.cursor(b, ctx.s, r && r.tile ? { tile: r.id } : r ? { round: r } : {});
    const st = el.kind !== "text" ? F.blockState(b, ctx.s, el.id, { ...c, now: ctx.nowMs() }) : { hidden: false, disabled: false };
    if (st.hidden && !ctx.design) return "";
    const body = elementHtml(ctx, el, r, st.disabled);
    return st.hidden ? `<div class="rj-ghost">${body}<div class="rj-note">Hidden until a flow shows it</div></div>` : body;
  }

  function elementHtml(ctx, el, r, off) {
    const b = ctx.b;
    const linked = (ctx.design || !!M.elementPath(b, el, r) || el.kind === "text" || el.kind === "button") && !off;
    switch (el.kind) {
      case "button":
        return btn(ctx, esc(el.label), act(el, r, "press"), "rj-main rj-wide", { disabled: !linked });
      case "text":
        return `<p class="rj-text">${esc(el.label)}</p>`;
      case "counter":
        return counterBody(ctx, el, r, linked);
      case "checkbox": {
        const path = ctx.design ? null : M.elementPath(b, el, r);
        const on = !!path && M.get(ctx.s, path) === true;
        return `<div class="rj-yn">${btn(ctx, `<span class="rj-box" aria-hidden="true">${on ? "✓" : ""}</span> ${esc(el.label)}`, act(el, r, "toggle"), `rj-toggle ${on ? "is-on" : ""}`, { pressed: on, disabled: !linked })}</div>`;
      }
      case "yesno":
        return yesnoBody(ctx, el, r, linked);
      case "list":
        return listBody(ctx, el, r, linked);
      default:
        return "";
    }
  }

  // A template (the designer's library mode, D109) links nothing, so it is never flagged as unlinked.
  const unlinked = (ctx, el) => !ctx.library && !el.link && el.kind !== "text" && el.kind !== "button";
  const note = (ctx, el) => (unlinked(ctx, el) ? `<div class="rj-note">Not linked: this block fills nothing.</div>` : "");

  // --- the stretch heading of a group repeated per stretch ----------------------------------------------

  // The stretches of the route as numbers (the Stretches tile, `f:sc_stretches`): the run's stretch is marked current (a
  // flow's advance and back move it), and a tap on a number shows that stretch's entries and its tiles on the map, so the
  // judge can correct one (model.js `view-round`). The note under them says where the stretch on show leads.
  function stretchStrip(ctx) {
    const { b, s } = ctx;
    const all = M.rounds(b);
    if (!all.length) {
      // a template, or a stage with no map: sample numbers so the tile shows what it is
      const sample = [1, 2, 3].map((i) => btn(ctx, i, { a: "view-round", id: "" }, `rj-dot${i === 1 ? " is-cur" : ""}`, { aria: `Stretch ${i}`, current: i === 1, always: true })).join("");
      return `<div class="rj-card rj-stretches"><div class="rj-navrow"><span class="rj-k">Stretches</span><div class="rj-rounds" role="group" aria-label="Stretches">${sample}</div></div><div class="rj-note">Pick a map to see its stretches.</div></div>`;
    }
    const cur = M.viewRound(b, s);
    const n = all.findIndex((r) => r.id === cur.id);
    const at = all.findIndex((r) => r.id === M.round(b, s).id);
    const reach = Object.keys(b.controls).find((id) => b.controls[id].checkpoint);
    const ender = M.closesLater(b);
    const status = (r) => {
      const v = !ctx.design && reach ? M.controlValue(s, reach, r.id) : undefined;
      return v === true ? "reached" : v === false ? "not reached" : "";
    };
    const dots = all.map((r, i) => {
      const st = status(r);
      const mark = st === "reached" ? "✓" : st === "not reached" ? "✕" : i < at ? "✓" : i + 1;
      const cls = `${i === at ? "is-cur" : ""} ${i === n && n !== at ? "is-view" : ""} ${st === "reached" ? "is-yes" : st === "not reached" ? "is-no" : ""}`;
      const name = `Stretch ${i + 1}${st ? ", checkpoint " + st : ""}${i === at ? ", current" : ""}${i === n && n !== at ? ", on show" : ""}`;
      return btn(ctx, mark, { a: "view-round", id: r.id }, `rj-dot ${cls}`, { aria: name, current: i === at, always: true });
    }).join("");
    // The run ended on a stretch the flow has moved on from: the judge still has to press End of run.
    const stuck = !ctx.design && ender && all.some((r) => M.controlValue(s, ender, r.id) === true);
    const tiles = cur.count != null ? `${cur.count} tile${cur.count === 1 ? "" : "s"}` : "";
    const where = M.isLastRound(b, cur) ? "from the last checkpoint" : `to checkpoint ${n + 1}`;
    const zone = cur.zone ? pill("holds the evacuation zone", "ok") : "";
    return `<div class="rj-card rj-stretches"><div class="rj-navrow"><span class="rj-k">Stretches</span><div class="rj-rounds" role="group" aria-label="Stretches">${dots}</div></div><div class="rj-note">${tiles ? `${tiles} ` : ""}${where} ${zone}</div>${stuck ? `<div class="rj-banner is-bad">The run ended in a stretch. Press End of run.</div>` : ""}</div>`;
  }

  // The heading of a group the Run flow draws once per stretch: which stretch its entries are for.
  function stretchHead(ctx, g) {
    const { b, s } = ctx;
    const all = M.rounds(b);
    if (!all.length) return `<h3 class="rj-gh">${esc(g.label)}</h3>`;
    const n = all.findIndex((r) => r.id === M.viewRound(b, s).id);
    return `<h3 class="rj-gh">${esc(g.label)} ${n + 1} of ${all.length}${ctx.design ? " " + pill("Scoring", "accent") : ""}</h3>`;
  }

  // --- tile bodies --------------------------------------------------------------------------------

  const wrap = (ctx, el, r) => {
    const body = elementBody(ctx, el, r);
    return body ? `<div class="rj-el rj-el-${el.kind}${unlinked(ctx, el) ? " is-unlinked" : ""}">${body}${note(ctx, el)}</div>` : "";
  };

  const blockTile = (ctx, id) => {
    const el = M.block(ctx.b, id);
    return el ? wrap(ctx, el) : "";
  };

  // A group's tile: the group the flows have switched it to (with the way back), under the heading for
  // its repeat: the stretch, or the tile `tile` when it is drawn in a tile's list.
  function groupTile(ctx, id, tile) {
    const { b, s } = ctx;
    const F = J.Flow;
    const shownId = ctx.design ? ctx.shown[id] || id : F.drawnGroup(b, s, id, tile || null);
    const g = M.group(b, shownId);
    if (!g) return "";
    const repeat = F.repeatOf(b, g);
    const r = repeat === "tile" ? (tile ? { id: tile, tile: true } : null) : repeat === "stretch" ? M.viewRound(b, s) : M.round(b, s);
    // A group of one block needs no heading of its own: the block's label says it. (A stretch group keeps its nav.)
    let head = g.members.length === 1 ? "" : `<h3 class="rj-gh">${esc(g.label)}</h3>`;
    if (repeat === "stretch") head = stretchHead(ctx, g);
    const switched = shownId !== id && !ctx.design // the edit view has its tabs
      ? `<div class="rj-banner rj-switched" role="status">Switched ${tile && ((s.flow || {}).switched || {})[F.switchKey(id, tile)] != null ? "this tile" : "the run"} to ${esc(g.label)} · ${btn(ctx, "Back", { a: "unswitch", slot: id, tile: tile || "" }, "rj-link rj-secondary", { aria: `Back to ${(M.group(b, id) || {}).label || id}` })}</div>`
      : "";
    const members = g.members.map((m) => M.block(b, m)).filter(Boolean);
    return `${head}${switched}<div class="rj-flow">${members.map((el) => wrap(ctx, el, r)).join("")}</div>`;
  }

  // The groups a flow shows for the open tile `key`, for the tile's list on the map.
  const tileGroupsHtml = (ctx, key) => J.Flow.tileGroups(ctx.b, ctx.s, key).map((t) => `<div class="rj-tilegroup">${groupTile(ctx, t.slot, key)}</div>`).join("");

  J.blocks = { elementBody, blockTile, groupTile, tileGroupsHtml, unlinked, stretchStrip };
})(window);
