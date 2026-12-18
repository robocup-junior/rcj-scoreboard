/*
 * The body of a block tile ("b:<id>": a checkbox, counter, Yes/No question, list or text) and of a
 * group tile ("g:<id>": its members stacked in member order, with the stretch heading and the
 * previous/next stretch buttons when the group repeats per stretch). Registers RCJJudge.blocks;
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
  const act = (el, r, op) => ({ a: "el", id: el.id, op, round: r ? r.id : "" });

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
        return `<li><span><b>${i + 1}.</b> ${esc(word)}</span>${btn(ctx, "Remove", { a: "el", id: el.id, op: `remove:${i}`, round: "" }, "rj-secondary", { aria: `Remove ${word} ${i + 1}`, disabled: !linked })}</li>`;
      })
      .join("");
    return `${lab}<div class="rj-plus">${buttons}</div><ol class="rj-list">${items || `<li class="rj-note">None yet.</li>`}</ol>`;
  }

  function counterBody(ctx, el, r, linked) {
    const b = ctx.b;
    const n = value(ctx, el, r);
    const fx = ctx.design ? null : M.controlEffect(b, ctx.s, el, r);
    const bounds = ctx.design ? { min: 0, max: null } : M.bounds(b, el, r);
    const step = (shown, bnd, on) => U.stepper(ctx, el.label, shown, bnd, (op) => act(el, r, op), on);
    const clear = () => btn(ctx, "Clear the answer", { a: "clear-answer", id: fx.by, round: r.id }, "rj-link rj-secondary");
    const lab = `<div class="rj-label">${esc(el.label)}</div>`;
    if (fx && fx.set != null) {
      return `${lab}${step(fx.set, bounds, false)}<div class="rj-note">Set to ${fx.set} because the checkpoint was not reached. Switch back to Yes or clear it to change. ${clear()}</div>`;
    }
    if (fx && fx.done) {
      return `${lab}${step(n, bounds, false)}<div class="rj-note">Final: the checkpoint was reached. Clear the answer to change it. ${clear()}</div>`;
    }
    if (fx && fx.atLeast != null) {
      const shown = M.resolveEntry({ ...fx, set: null }, n, bounds);
      const floor = shown <= fx.atLeast;
      return `${lab}${step(shown, { min: floor ? shown : bounds.min, max: bounds.max }, linked)}<div class="rj-note">${floor ? `At least ${fx.atLeast} because the checkpoint was not reached.` : `${shown} is more than the ${fx.atLeast} the checkpoint answer asks for.`} ${clear()}</div>`;
    }
    const plus = fx && fx.add ? `<div class="rj-note">+${fx.add} from the checkpoint answer</div>` : "";
    return `${lab}${step(n, bounds, linked)}${plus}`;
  }

  // The body of one block for stretch `r` (the current one unless the caller says otherwise).
  function elementBody(ctx, el, r) {
    const b = ctx.b;
    if (r === undefined) r = M.round(b, ctx.s);
    const linked = ctx.design || !!M.elementPath(b, el, r) || el.kind === "text";
    switch (el.kind) {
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
  const unlinked = (ctx, el) => !ctx.library && !el.link && el.kind !== "text";
  const note = (ctx, el) => (unlinked(ctx, el) ? `<div class="rj-note">Not linked: this block fills nothing.</div>` : "");

  // --- the stretch heading and navigator of a group repeated per stretch --------------------------

  function stretchNav(ctx, g) {
    const { b, s } = ctx;
    const all = M.rounds(b);
    if (!all.length) return `<h3 class="rj-gh">${esc(g.label)}</h3>`;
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
    const prev = btn(ctx, "←", { a: "round", id: all[n - 1] ? all[n - 1].id : "" }, "rj-sq", { always: true, disabled: n === 0, aria: "Previous stretch" });
    const next = btn(ctx, "→", { a: "round", id: all[n + 1] ? all[n + 1].id : "" }, "rj-sq", { always: true, disabled: n === all.length - 1 || stuck, aria: "Next stretch" });
    return `<div class="rj-nav"><h3 class="rj-gh">${esc(g.label)} ${n + 1} of ${all.length}${ctx.design ? " " + pill("Scoring", "accent") : ""}</h3><div class="rj-navrow">${prev}<div class="rj-rounds" role="group" aria-label="Stretches">${dots}</div>${next}</div><div class="rj-note">${tiles ? `${tiles} ` : ""}${where}</div>${stuck ? `<div class="rj-banner is-bad">The run ended in this stretch. Press End of run.</div>` : ""}</div>`;
  }

  // --- tile bodies --------------------------------------------------------------------------------

  const blockTile = (ctx, id) => {
    const el = M.block(ctx.b, id);
    return el ? `<div class="rj-el${unlinked(ctx, el) ? " is-unlinked" : ""}">${elementBody(ctx, el)}${note(ctx, el)}</div>` : "";
  };

  function groupTile(ctx, id) {
    const g = M.group(ctx.b, id);
    if (!g) return "";
    const head = g.repeat === "stretch" ? stretchNav(ctx, g) : `<h3 class="rj-gh">${esc(g.label)}</h3>`;
    const members = g.members.map((m) => M.block(ctx.b, m)).filter(Boolean);
    return `${head}${members.map((el) => `<div class="rj-el${unlinked(ctx, el) ? " is-unlinked" : ""}">${elementBody(ctx, el)}${note(ctx, el)}</div>`).join("")}`;
  }

  J.blocks = { elementBody, blockTile, groupTile, unlinked };
})(window);
