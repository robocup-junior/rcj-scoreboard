/*
 * What an entry on the judge screen means: where each element, chip and control reads and writes in
 * the judge log (v2: inputs, controls, clock), and the one place that knows a screen's links. Pure
 * functions of the bundle (rescue.judge.bundle.build) and the state; nothing here draws, stores or
 * scores (the score is the server's, D117).
 *
 * A change is { label, edits: [{ path, to }] }: paths into the state ("inputs", id, row, field);
 * `to` null deletes the key. events.js applies a change and logs it.
 *
 * Browser: window.RCJJudge.Model.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});

  const get = (obj, path) => path.reduce((o, k) => (o == null ? undefined : o[k]), obj);
  const copy = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));

  // Sets `path` in `obj` (null deletes it), making the containers on the way.
  function set(obj, path, value) {
    if (!path.length) return;
    let o = obj;
    for (let i = 0; i < path.length - 1; i++) {
      const k = path[i];
      if (o[k] == null || typeof o[k] !== "object") o[k] = {};
      o = o[k];
    }
    const last = path[path.length - 1];
    if (value == null) delete o[last];
    else o[last] = copy(value);
    // The stretch cursor of a flow (flow_eval.js) is read from `round` by the rest of the page.
    if (path.length === 2 && path[0] === "flow" && path[1] === "round" && value != null) { obj.round = value; delete obj.view; } // the run moved: show it
  }

  const rounds = (b) => (b.map && b.map.rounds) || [];
  const round = (b, s) => {
    const all = rounds(b);
    return all.find((r) => r.id === s.round) || all[0] || null;
  };
  // The stretch the panel and the map show: the one the judge opened from the stretch strip (`s.view`), else the one
  // the run is on.
  const viewRound = (b, s) => rounds(b).find((r) => r.id === s.view) || round(b, s);
  const isLastRound = (b, r) => {
    const all = rounds(b);
    return !all.length || (r && all[all.length - 1].id === r.id);
  };

  // --- blocks, groups and the grid ----------------------------------------------------------------

  const block = (b, id) => b.screen.blocks.find((x) => x.id === id) || null;
  const group = (b, id) => b.screen.groups.find((x) => x.id === id) || null;
  // Does the Run flow show the group now (for the stretch the judge is on)? flow_eval.js reads the flow.
  const groupShown = (b, s, g) => J.Flow.runShows(b, s, g.id, J.Flow.cursor(b, s));

  // The tiles of `page` for `device`: the stored arrangement, or (the device has none) the landscape
  // one stacked full width in reading order, top to bottom, left to right (px, 8 apart).
  function arrangement(b, page, device) {
    const all = (b.screen.layouts || {})[page] || {};
    if (all[device]) return { tiles: all[device], stacked: false };
    const land = (all.land || []).slice().sort((p, q) => p.y - q.y || p.x - q.x);
    const w = b.tiles.grid.width[device];
    let y = 0;
    return { stacked: true, tiles: land.map((t) => { const o = { ref: t.ref, x: 0, y, w, h: t.h }; y += t.h + 8; return o; }) };
  }

  const input = (b, id) => b.inputs[id] || null;
  const isRoundInput = (b, id) => ["stretches", "last_stretch"].includes((input(b, id) || {}).rows);
  const label = (b, id) => (input(b, id) || {}).label || id;

  // --- controls -----------------------------------------------------------------------------------

  const control = (b, id) => b.controls[id] || null;
  const controlRow = (b, id, r) => (control(b, id).per !== "run" && r ? r.id : "run");
  const controlValue = (s, id, row) => ((s.controls || {})[id] || {})[row];
  // The control that asks "Robot moved on / The run ended here" after a No, if the rules have one.
  const closesLater = (b) => Object.keys(b.controls).find((id) => b.controls[id].closes_later) || null;

  // What the answers of the round controls do to a counter that fills a field of the round's list
  // (display only; the server derives the number from the log): { set, atLeast, add, by, done } or
  // null. Adds sum, an at-least raises the sum to its number, a set replaces it all.
  function controlEffect(b, s, el, r, o) {
    const F = J.Flow;
    const flow = F.scoreEffect(b, s, el, r, o);
    let fx = legacyEffect(b, s, el, r);
    if (flow) {
      fx = fx || { set: null, atLeast: null, add: 0, by: flow.by };
      fx.add += flow.add;
      if (flow.atLeast != null) fx.atLeast = fx.atLeast == null ? flow.atLeast : Math.max(fx.atLeast, flow.atLeast);
      if (flow.set != null) fx.set = flow.set;
    }
    const link = el.link || {};
    if (link.field && r && r.input && isRoundInput(b, link.input)) {
      const by = F.closedBy(b, s, r);
      if (by) { fx = fx || { set: null, atLeast: null, add: 0, by }; fx.done = true; fx.by = fx.by || by; }
    }
    return fx;
  }

  // The effect of the controls' own `when` rules (a rule set from before the score rules).
  function legacyEffect(b, s, el, r) {
    const link = el.link || {};
    if (!link.field || !r || !r.input || !isRoundInput(b, link.input)) return null;
    let found = null;
    Object.keys(b.controls).forEach((id) => {
      const c = b.controls[id];
      const v = c.per === "round" ? controlValue(s, id, r.id) : undefined;
      if (v == null) return;
      (c.when || []).forEach((rule) => {
        if (rule.mirror || rule.is !== v) return; // a mirror is a copy of a score rule kept for revert safety
        (rule.do || []).forEach((a) => {
          if (a.input !== r.input || a.field !== link.field || (a.op !== "set" && a.op !== "add" && a.op !== "at_least")) return;
          found = found || { set: null, atLeast: null, add: 0, by: id };
          if (a.op === "set") found.set = a.value;
          else if (a.op === "at_least") found.atLeast = found.atLeast == null ? a.value : Math.max(found.atLeast, a.value);
          else found.add += a.n;
        });
      });
    });
    return found;
  }

  // The number an entry becomes under the controls: the entry plus every add, raised to the highest
  // at-least, replaced by a set, then held inside the bounds. The browser's copy of
  // rescue.judge.controls.resolve (display only: the server's number is the score); both are held to
  // rescue/tests/fixtures/judge_controls.json. `fx` is controlEffect's answer (null: no rule applies).
  function resolveEntry(fx, entered, bounds) {
    let v = entered;
    if (fx) {
      v = fx.set != null ? fx.set : Math.max(entered + fx.add, fx.atLeast == null ? -Infinity : fx.atLeast);
    }
    if (bounds && bounds.min != null) v = Math.max(v, bounds.min);
    if (bounds && bounds.max != null) v = Math.min(v, bounds.max);
    return v;
  }

  // Takes the answer of a round control back (Undo-able like any change).
  function clearAnswer(b, s, id, r) {
    const path = ["controls", id, controlRow(b, id, r)];
    if (get(s, path) == null) return null;
    const edits = [{ path, to: null }];
    const ender = closesLater(b);
    if (ender && ender !== id && get(s, ["controls", ender, controlRow(b, ender, r)]) != null) {
      edits.push({ path: ["controls", ender, controlRow(b, ender, r)], to: null });
    }
    return { label: `${control(b, id).label} (stretch ${roundNumber(b, r)}): answer cleared`, edits };
  }

  // --- elements -----------------------------------------------------------------------------------

  // The path of the number or flag an element fills for round `r`, or null (Not linked).
  function elementPath(b, el, r) {
    const link = el.link;
    if (!link) return null;
    if (link.control) {
      if (!control(b, link.control)) return null;
      return ["controls", link.control, controlRow(b, link.control, r)];
    }
    if (!link.input || !input(b, link.input)) return null;
    if (!link.field) return ["inputs", link.input];
    // A block of a tile group fills the field of the row on the open tile (a blue tile's visits).
    if (r && r.tile) {
      const found = chipRows(b).find((x) => x.row.input === link.input && x.row.tile === r.id);
      return found && (input(b, link.input).fields || {})[link.field] ? ["inputs", link.input, found.row.id, link.field] : null;
    }
    if (isRoundInput(b, link.input)) {
      if (!r || !r.input || !(input(b, r.input).fields || {})[link.field]) return null;
      return ["inputs", r.input, r.id, link.field];
    }
    return null;
  }

  // { min, max } of a counter element.
  function bounds(b, el, r) {
    const link = el.link || {};
    const spec = link.field
      ? ((input(b, (r && r.input) || link.input) || {}).fields || {})[link.field]
      : input(b, link.input);
    if (!spec) return { min: 0, max: null };
    return { min: spec.min == null ? 0 : spec.min, max: spec.max == null ? null : spec.max };
  }

  // The current value of an element for round `r`: a number, true/false/undefined, or a list.
  function elementValue(b, s, el, r) {
    const path = elementPath(b, el, r);
    if (!path) return el.kind === "list" ? [] : undefined;
    const v = get(s, path);
    if (el.kind === "counter") return typeof v === "number" ? v : 0;
    if (el.kind === "list") return Array.isArray(v) ? v : [];
    return v;
  }

  // The list element's choice field: { key, options, limit } for the + buttons.
  function listChoice(b, el) {
    const spec = input(b, (el.link || {}).input);
    if (!spec) return null;
    const key = Object.keys(spec.fields).find(
      (k) => spec.fields[k].kind === "choice" && ["judge", "judge-on-map"].includes(spec.fields[k].side),
    );
    return key ? { key, options: spec.fields[key].options, limit: (spec.limit || {})[key] || {} } : null;
  }

  const countOf = (list, key, option) => list.filter((row) => row[key] === option).length;

  function optionLabel(b, el, option) {
    const choice = listChoice(b, el);
    const found = choice && choice.options.find((o) => o.key === option);
    return found ? found.label : option;
  }

  // What the judge did with `el`, as a change: ops are counter "inc"/"dec", checkbox "toggle",
  // yesno "yes"/"no"/"toggle", list "add:<option>" / "remove:<index>".
  function elementEdit(b, s, el, r, op) {
    const path = elementPath(b, el, r);
    if (!path) return null;
    const name = el.label || "Element";
    const where = r && !r.tile && elementPathIsRound(path) ? ` (stretch ${roundNumber(b, r)})` : "";
    const value = get(s, path);
    switch (el.kind) {
      case "counter": {
        const { min, max } = bounds(b, el, r);
        const entry = typeof value === "number" ? value : 0;
        // Under an "at least" rule the number the judge sees is the raised one: a tap moves from it.
        const fx = controlEffect(b, s, el, r);
        const shift = fx && fx.atLeast != null ? resolveEntry({ ...fx, set: null }, entry, null) - fx.add - entry : 0;
        if (shift > 0 && op === "dec") return null; // already at the floor
        const now = entry + shift;
        const next = Math.max(min, Math.min(max == null ? Infinity : max, now + (op === "inc" ? 1 : -1)));
        if (next === entry) return null;
        return { label: `${name}${where}: ${next}`, edits: [{ path, to: next }] };
      }
      case "checkbox": {
        const next = value !== true;
        return { label: `${name}: ${next ? "ticked" : "not ticked"}`, edits: [{ path, to: next }] };
      }
      case "yesno":
        return yesnoEdit(b, s, el, r, path, op, name, where);
      case "list": {
        const list = Array.isArray(value) ? value.slice() : [];
        const choice = listChoice(b, el);
        if (!choice) return null;
        if (op.startsWith("add:")) {
          const option = op.slice(4);
          const cap = choice.limit[option];
          if (cap != null && countOf(list, choice.key, option) >= cap) return null;
          list.push({ [choice.key]: option });
          return { label: `${name}: added ${optionLabel(b, el, option).toLowerCase()}`, edits: [{ path, to: list }] };
        }
        const index = Number(op.slice(7));
        if (!(index >= 0 && index < list.length)) return null;
        const [gone] = list.splice(index, 1);
        return {
          label: `${name}: removed ${optionLabel(b, el, gone[choice.key]).toLowerCase()} ${index + 1}`,
          edits: [{ path, to: list }],
        };
      }
      default:
        return null;
    }
  }

  const elementPathIsRound = (path) => path[0] === "inputs" && path.length === 4;

  function yesnoEdit(b, s, el, r, path, op, name, where) {
    const now = get(s, path);
    const next = op === "yes" ? true : op === "no" ? false : op === "clear" ? null : now === true ? null : true;
    if (next === (now === undefined ? null : now)) return null;
    const words = next === true ? "Yes" : next === false ? "No" : "not answered";
    const edits = [{ path, to: next }];
    const ender = closesLater(b);
    const id = (el.link || {}).control;
    // Yes takes the "run ended here / moved on" answer of the round back (it is a question about No).
    if (id && ender && id !== ender && next !== false && control(b, id).per === "round") {
      const answer = ["controls", ender, controlRow(b, ender, r)];
      if (get(s, answer) != null) edits.push({ path: answer, to: null });
    }
    return { label: `${name}${where}: ${words}`, edits };
  }

  // After No on a round control: the follow-up answer ("moved on" false / "ended here" true).
  function endedEdit(b, s, r, how) {
    const ender = closesLater(b);
    if (!ender) return null;
    const path = ["controls", ender, controlRow(b, ender, r)];
    const next = how === "ended";
    if (get(s, path) === next) return null;
    return {
      label: `Stretch ${roundNumber(b, r)}: ${next ? "the run ended here" : "robot moved on"}`,
      edits: [{ path, to: next }],
    };
  }

  const roundNumber = (b, r) => rounds(b).findIndex((x) => x.id === r.id) + 1;

  // --- map rows -----------------------------------------------------------------------------------

  // The fields of a row's input the judge fills on the map: the tick that scores it and the numbers.
  function rowFields(b, row) {
    const spec = input(b, row.input);
    if (!spec) return { kind: "none", tick: null, numbers: [] };
    if (spec.type !== "list") return { kind: "ticks", tick: null, numbers: [] };
    const mine = Object.keys(spec.fields).filter((k) =>
      ["judge", "judge-on-map"].includes(spec.fields[k].side),
    );
    const numbers = mine
      .filter((k) => ["count", "capped", "number"].includes(spec.fields[k].kind))
      .map((k) => ({ key: k, ...spec.fields[k] }));
    return { kind: "list", tick: mine.find((k) => spec.fields[k].kind === "tick") || null, numbers };
  }

  function rowEntry(s, row) {
    return ((s.inputs || {})[row.input] || {})[row.id];
  }

  // { done, values } of a row: done (scored), and the numbers the judge entered on it.
  function rowState(b, s, row) {
    const fields = rowFields(b, row);
    const entry = rowEntry(s, row);
    if (fields.kind === "ticks") return { done: entry === true, values: {} };
    const e = entry && typeof entry === "object" ? entry : {};
    const values = {};
    fields.numbers.forEach((f) => (values[f.key] = typeof e[f.key] === "number" ? e[f.key] : 0));
    const counted = fields.numbers.some((f) => values[f.key] > 0);
    return { done: fields.tick ? e[fields.tick] === true : counted, values };
  }

  // Tapping a row's chip: toggles its tick; a row with only numbers (a blue tile) just gets selected.
  function rowToggle(b, s, row, name) {
    const fields = rowFields(b, row);
    if (fields.kind === "ticks") {
      const on = rowEntry(s, row) !== true;
      return { label: `${name}: ${on ? "scored" : "not scored"}`, edits: [{ path: ["inputs", row.input, row.id], to: on }] };
    }
    if (fields.kind === "list" && fields.tick) {
      const on = !rowState(b, s, row).done;
      return {
        label: `${name}: ${on ? "scored" : "not scored"}`,
        edits: [{ path: ["inputs", row.input, row.id, fields.tick], to: on }],
      };
    }
    return null;
  }

  function rowStep(b, s, row, key, d, name) {
    const f = rowFields(b, row).numbers.find((n) => n.key === key);
    if (!f) return null;
    const now = rowState(b, s, row).values[key];
    const low = f.min == null ? 0 : Math.max(f.min, 0);
    const next = Math.max(low, Math.min(f.max == null ? Infinity : f.max, now + d));
    if (next === now) return null;
    return {
      label: `${name}: ${f.label.toLowerCase()} ${next}`,
      edits: [{ path: ["inputs", row.input, row.id, key], to: next }],
    };
  }

  // Every chip row of the map as { chip (id), row }, in the order the bundle lists them.
  function chipRows(b) {
    const out = [];
    const chips = (b.map && b.map.chips) || {};
    Object.keys(chips).forEach((id) => chips[id].forEach((row) => out.push({ chip: id, row })));
    return out;
  }

  const tileRows = (b, key) => chipRows(b).filter((x) => x.row.tile === key);

  // What a map tile shows and does: its rows, how many of its ticks are done, the count entered on it.
  // `lone` is the one-tap case: exactly one row and it is a plain tick (no numbers to enter).
  function tileSummary(b, s, key) {
    const rows = tileRows(b, key);
    let ticks = 0, done = 0, count = 0, numbers = false;
    rows.forEach(({ row }) => {
      const f = rowFields(b, row);
      const st = rowState(b, s, row);
      if (f.kind === "ticks" || f.tick) { ticks += 1; if (st.done) done += 1; }
      if (f.numbers.length) { numbers = true; count += st.values[f.numbers[0].key]; }
    });
    // A tile a flow shows blocks on (the tile groups) opens its list even when it holds one plain tick.
    const extra = J.Flow.tileGroups(b, s, key).length > 0;
    return { rows, ticks, done, count, numbers, extra, lone: rows.length === 1 && ticks === 1 && !numbers && !extra };
  }

  const chipLabel = (b, id) => (b.screen.chips.find((c) => c.id === id) || {}).label || id;

  // The name a row goes by: its chip's word, with the direction on a Line tile passed both ways.
  function rowName(b, chip, row) {
    const same = ((b.map.chips || {})[chip] || []).filter((r) => r.tile === row.tile);
    const dir = /#(\d+)$/.exec(row.id);
    const word = row.name || chipLabel(b, chip);
    if (row.wall) return `${word} · ${row.wall.length === 2 ? `${row.wall.toUpperCase()} corner` : `${row.wall} wall`}`;
    return same.length > 1 && dir && b.league === "line" ? `${word} · direction ${Number(dir[1]) + 1}` : word;
  }

  // The paths a review correction touched, as strings, for the "Corrected in review" mark.
  function correctedPaths(events) {
    const out = new Set();
    (events || []).forEach((e) => {
      if (!e.review) return;
      (e.sets || (e.set ? [e.set] : [])).forEach((x) => out.add(x.path.join("/")));
    });
    return out;
  }


  // --- what a tap does ------------------------------------------------------------------------------

  // The effect of a tap `a` ({ type, id, op, ... } from the renderer): { change, set, after, toast },
  // or null when the tap is not about the screen's entries. `change` is a Model change to log,
  // `set` page state to set at once ({ selected_row, floor }), `strip` the words of the strip that tells
  // the stretch a flow closed (`closed`: its id), `toast` a word for the judge. The flows react to a tap
  // (advance, back, switch) on the Scoring page only: an answer corrected in Review changes the answer
  // and the score, not where the judge is.
  function tap(b, s, a, page) {
    const r = (id) => rounds(b).find((x) => x.id === id) || round(b, s);
    switch (a.type) {
      case "el": {
        const el = block(b, a.id);
        const cur = a.tile ? { id: a.tile, tile: true } : r(a.round);
        const change = el && el.kind !== "button" ? elementEdit(b, s, el, cur, a.op) : null;
        // A stretch the judge went back to is corrected, not played: only the answer is logged (the score follows from
        // it), and no flow moves the run, switches a group or closes a stretch for it.
        const back = cur && !cur.tile && cur.id !== (round(b, s) || {}).id;
        if (!el || page !== "scoring" || back) return { change };
        // The flows react to the answer in the same entry of the log (one Undo takes both).
        const c = J.Flow.cursor(b, s, a.tile ? { tile: a.tile } : { round: cur });
        const out = J.Flow.withReaction(b, s, change, el.id, el.kind === "button" ? { ...c, pressed: el.id } : c, `${el.label}: pressed`);
        return { change: out.change, strip: out.strip, closed: out.closed, toast: out.toast };
      }
      case "unswitch": return { change: J.Flow.unswitch(b, s, a.slot, a.tile || null) };
      case "clear-answer": return { change: clearAnswer(b, s, a.id, r(a.round)) };
      case "ended": return { change: endedEdit(b, s, r(a.round), a.how) };
      case "floor": return { set: { floor: Number(a.id), selected_row: null } };
      case "select-tile": return { set: { selected_row: a.id || null } };
      // A number of the stretch strip: look at (and correct) that stretch; the run's own stretch shows again by
      // tapping its number.
      case "view-round": return { set: { view: a.id === (round(b, s) || {}).id ? null : a.id, selected_row: null } };
      case "tile": {
        const sum = tileSummary(b, s, a.id);
        if (!sum.rows.length && !sum.extra) return null;
        if (!sum.lone) return { set: { selected_row: s.selected_row === a.id ? null : a.id } };
        const { chip, row } = sum.rows[0];
        const name = rowName(b, chip, row);
        const change = rowToggle(b, s, row, name);
        const cur = viewRound(b, s);
        const away = change && cur && row.round && row.round !== cur.id;
        const on = change && change.edits[0].to;
        return {
          change, set: { selected_row: null },
          toast: away ? `${name} is in stretch ${roundNumber(b, rounds(b).find((x) => x.id === row.round))}. ${on ? "Counted" : "Removed"}.` : null,
        };
      }
      case "row": { const { chip, row } = rowById(b, a.id, a.chip); return { change: rowToggle(b, s, row, rowName(b, chip, row)) }; }
      case "row-step": { const { chip, row } = rowById(b, a.id, a.chip); return { change: rowStep(b, s, row, a.key, Number(a.d), rowName(b, chip, row)) }; }
      default: return null;
    }
  }
  const rowById = (b, id, chip) => ({ chip, row: b.map.chips[chip].find((x) => x.id === id) });

  J.Model = {
    get, set, copy, rounds, round, viewRound, isLastRound, input, label, control, controlRow,
    block, group, groupShown, arrangement, controlValue, controlEffect, resolveEntry, clearAnswer, closesLater, elementPath, elementValue, elementEdit, endedEdit, bounds,
    listChoice, countOf, optionLabel, roundNumber, rowFields, rowEntry, rowState, rowToggle, rowStep,
    chipRows, tileRows, tileSummary, chipLabel, rowName, correctedPaths, isRoundInput, tap,
  };
})(window);
