/*
 * The flow graph of a judge screen (format v3) on the judge's side: what a group is (once per
 * stretch, once per tile, once), when it shows, which blocks are hidden or disabled, which group a
 * tile has been switched to, what a tap makes the page do (advance, back, switch), and the numbers
 * the rule set's score rules give (display only: the score is the server's, D117). Pure functions of
 * the bundle and the judge state; nothing here draws or stores.
 *
 *   FLOW = { nodes: [{ id, type: loop|src|cond|cmp|and|or|not|act, ... }], links: [{ from, to }] }
 *   bundle.screen.flows = { run: FLOW, "<group id>": FLOW, ... }
 *
 * The server upgrades every document to the flow format on read, so `bundle.screen.flows` is always there.
 * rescue/judge/flows.py (repeat_of, root_slot, run_shows) is the server's twin of the group functions.
 *
 * The state a flow adds is `state.flow = { round, switched: { "<slot>@t<tile>" | "<slot>": group } }`.
 * `round` is the stretch the judge is on (Model.set mirrors it into `state.round`, which the rest of
 * the page reads). Every change of it is an event of the log ({ path: ["flow", ...], to }), so a
 * reload replays it (Flow.restore) and Undo takes it back. The tile is page state (`selected_row`).
 *
 * The cursor `c` of the functions below: { round (the round row or null), tile (a tile key or null),
 * now (ms), pressed (a button block id: its answer is Yes while the flow reacts to the tap) }.
 *
 * Browser: window.RCJJudge.Flow.
 */
(function (root) {
  "use strict";

  const J = (root.RCJJudge = root.RCJJudge || {});
  const M = () => J.Model;

  const EVENT = ["advance", "back", "switch"];
  const LOOP = { stretches: "stretch", tiles: "tile", once: "once" };

  const flowsOf = (b) => (b.screen && b.screen.flows) || {};
  const flowOf = (b, key) => flowsOf(b)[key] || { nodes: [], links: [] };
  const ins = (f, id) => (f.links || []).filter((l) => l.to === id).map((l) => f.nodes.find((n) => n.id === l.from)).filter(Boolean);

  function allActs(b) {
    const out = [];
    Object.entries(flowsOf(b)).forEach(([key, f]) => (f.nodes || []).filter((n) => n.type === "act").forEach((act) => out.push({ key, f, act })));
    return out;
  }

  // --- the cursor and the facts a flow reads ----------------------------------------------------------

  // The cursor of the page now: the stretch the judge is on and the tile that is open.
  function cursor(b, s, over) {
    return { round: M().round(b, s), tile: s.selected_row || null, ...(over || {}) };
  }

  const yesNo = (v) => (v === true ? "yes" : v === false ? "no" : undefined);

  // A tile's kind or linearity from the map's facts (the bundle says linear: true | false; the flows say linear | floating).
  function tileFact(b, tile, name) {
    const v = (((b.map && b.map.tiles) || {})[tile] || {})[name];
    return name === "linear" && typeof v === "boolean" ? (v ? "linear" : "floating") : v;
  }

  // The value of the block `id` as an answer ("yes", "no" or undefined): a Yes/No question reads its
  // control (at the row it lives on), a checkbox or any linked block its flag, a button is Yes while
  // its tap is being handled.
  function answer(b, s, id, c) {
    const el = M().block(b, id);
    if (!el) return undefined;
    if (c.pressed === id) return "yes";
    if (el.kind === "button") return undefined;
    return yesNo(M().elementValue(b, s, el, rowOf(b, el, c)));
  }

  // The row a block's value lives on: the stretch (a round group), the tile (a tile group) or none.
  function rowOf(b, el, c) {
    const g = groupOfBlock(b, el.id);
    const rep = g ? repeatOf(b, g) : "once";
    return rep === "tile" ? (c.tile ? { id: c.tile, tile: true } : null) : rep === "stretch" ? c.round : c.round || null;
  }

  const groupOfBlock = (b, id) => b.screen.groups.find((g) => g.members.includes(id)) || null;

  // The server's time: the caller's, else the page's clock (the judge page puts it on the state).
  const nowOf = (s, now) => (now != null ? now : s.nowMs ? s.nowMs() : Date.now());

  const secondsIn = (s, now) => {
    const clock = s.clock || {};
    if (clock.seconds != null) return clock.seconds;
    return clock.started_ms ? Math.max(0, Math.floor((now - clock.started_ms) / 1000)) : 0;
  };

  // Facts the score rules and the flow's sources read: { map: {kind, zone, victims, linear}, run: {...} }.
  function facts(b, s, c) {
    const rounds = M().rounds(b);
    const r = c.round;
    const clock = s.clock || {};
    const now = nowOf(s, c.now);
    return {
      map: { kind: c.tile ? tileFact(b, c.tile, "kind") : undefined, linear: c.tile ? tileFact(b, c.tile, "linear") : undefined, zone: !!(r && r.zone), hasZone: rounds.some((x) => x.zone), victims: ((b.map && b.map.facts) || {}).victims },
      run: {
        clock: !!clock.started_ms && clock.seconds == null,
        left: b.limit == null ? undefined : Math.max(0, b.limit - secondsIn(s, now)),
        round: roundNo(b),
        last: !!r && (r.last != null ? !!r.last : M().isLastRound(b, r)),
      },
    };
  }

  function srcValue(b, s, n, c) {
    const f = facts(b, s, c);
    switch (n.key) {
      case "answer": return answer(b, s, n.block, c);
      case "m_kind": return f.map.kind;
      case "m_zone": return f.map.zone ? "yes" : "no";
      case "m_has_zone": return f.map.hasZone ? "yes" : "no";
      case "m_victims": return f.map.victims;
      case "m_linear": return f.map.linear;
      case "r_clock": return f.run.clock ? "yes" : "no";
      case "r_left": return f.run.left;
      case "r_round": return f.run.round;
      case "r_last": return f.run.last ? "yes" : "no";
      default: return undefined;
    }
  }

  // --- evaluating a flow graph ------------------------------------------------------------------------

  // `seen`: what each node said, so a node is worked out once; one still being worked out (a circle) says nothing.
  function ev(b, s, f, n, c, seen) {
    seen = seen || new Map();
    if (!seen.has(n.id)) {
      seen.set(n.id, undefined);
      seen.set(n.id, says(b, s, f, n, c, seen));
    }
    return seen.get(n.id);
  }

  function says(b, s, f, n, c, seen) {
    const I = ins(f, n.id);
    const sub = (x) => ev(b, s, f, x, c, seen);
    switch (n.type) {
      case "loop": return true;
      case "src": return srcValue(b, s, n, c);
      case "cond": {
        const v = I[0] && sub(I[0]);
        if (v === undefined) return false;
        return String(v) === String(n.val);
      }
      case "cmp": {
        const v = I[0] && sub(I[0]);
        const k = Number(n.n);
        if (typeof v !== "number") return false;
        return { "<": v < k, "≤": v <= k, "=": v === k, "≥": v >= k, ">": v > k }[n.op];
      }
      case "and": return I.length > 0 && I.every((x) => !!sub(x));
      case "or": return I.some((x) => !!sub(x));
      case "not": return I[0] ? !sub(I[0]) : false;
      default: return undefined;
    }
  }

  // An act runs when any of its inputs is true (a loop is always true).
  const active = (b, s, f, act, c) => {
    const seen = new Map();
    return ins(f, act.id).some((x) => !!ev(b, s, f, x, c, seen));
  };

  function upLoop(f, id, seen) {
    seen = seen || new Set();
    if (seen.has(id)) return null;
    seen.add(id);
    for (const n of ins(f, id)) {
      if (n.type === "loop") return n;
      const found = upLoop(f, n.id, seen);
      if (found) return found;
    }
    return null;
  }

  // --- groups: slots, repeat, shown, switched -----------------------------------------------------------

  // The groups that have a tile on some page and device.
  const placedGroups = (b) => {
    const out = new Set();
    Object.values((b.screen && b.screen.layouts) || {}).forEach((devices) => Object.values(devices).forEach((tiles) => tiles.forEach((t) => { if (t.ref.startsWith("g:")) out.add(t.ref.slice(2)); })));
    return out;
  };

  // A switch that reads no answer and no button: it reads map and run facts only, so it is state.
  const isState = (f, n) => n.type === "act" && n.do === "switch" && (n.tgt || "").startsWith("g:") && !upBlocks(f, n.id).size;
  const runSwitches = (b) => { const run = flowOf(b, "run"); return (run.nodes || []).filter((n) => isState(run, n) && ins(run, n.id).length); };

  // The group whose tile a Run-flow switch takes: the first one the Run flow shows that has a tile (or null).
  // Python: flows.run_host.
  function runHost(b) {
    const run = flowOf(b, "run"), placed = placedGroups(b);
    const act = (run.nodes || []).find((n) => n.type === "act" && n.do === "show" && (n.tgt || "").startsWith("g:") && placed.has(n.tgt.slice(2)) && ins(run, n.id).length);
    return act ? act.tgt.slice(2) : null;
  }

  // The group whose tile `gid` is drawn in: itself when it has a tile, else the group whose flow switches to
  // it (a group reached only by a switch takes that group's place). Python: flows.root_slot.
  function slotOf(b, gid, depth) {
    depth = depth || 0;
    if (placedGroups(b).has(gid) || depth > 6) return gid;
    for (const [key, f] of Object.entries(flowsOf(b))) {
      if (key !== "run" && (f.nodes || []).some((n) => n.type === "act" && n.do === "switch" && n.tgt === `g:${gid}`)) return slotOf(b, key, depth + 1);
    }
    return runSwitches(b).some((n) => n.tgt === `g:${gid}`) ? runHost(b) || gid : gid;
  }

  // The Run flow's connected show actions for the group. Python: flows.run_shows.
  const showActs = (b, gid) => {
    const run = flowOf(b, "run");
    return (run.nodes || []).filter((n) => n.type === "act" && n.do === "show" && n.tgt === `g:${gid}` && ins(run, n.id).length);
  };

  // "stretch" | "tile" | "once" | "never": from the loop above the Run flow's action that shows the group (the
  // first one that hangs on a loop). Without one, a group whose tile draws a block kept per stretch is
  // "stretch" (it follows the stretch on show), any other "once". Python: flows.repeat_of.
  function repeatOf(b, g) {
    const run = flowOf(b, "run");
    const slot = slotOf(b, g.id);
    const acts = showActs(b, slot);
    if (!acts.length) return "never";
    const loop = acts.map((a) => upLoop(run, a.id)).find(Boolean);
    const over = loop ? LOOP[loop.over] : "once";
    if (over !== "once") return over;
    const feeds = b.screen.groups.some((x) => slotOf(b, x.id) === slot && x.members.some((m) => M().perRound(b, M().block(b, m))));
    return feeds ? "stretch" : "once";
  }

  // Does the Run flow show the group (its slot) now: for the stretch and tile of `c`?
  function runShows(b, s, gid, c) {
    const slot = slotOf(b, gid);
    const run = flowOf(b, "run");
    // on a stretch or tile a Run-flow switch holds, the host's tile is drawn too, for the switched-in group
    const shown = showActs(b, slot).some((a) => active(b, s, run, a, c))
      || (slot === runHost(b) && runSwitches(b).some((n) => active(b, s, run, n, c)));
    if (!shown) return false;
    return !allActs(b).some(({ f, act }) => act.do === "hide" && act.tgt === `g:${slot}` && active(b, s, f, act, c));
  }

  const switchKey = (slot, tile) => (tile ? `${slot}@t${tile}` : slot);

  // The group `slot` (or `from`, the one a tap put there) draws at `c` once the switches that read no answer
  // and no button are applied: they read only map and run facts, so they are state, not a tap's effect.
  function stateGroup(b, s, slot, c, from) {
    const holds = (flow) => (n) => isState(flow, n) && M().group(b, n.tgt.slice(2)) && active(b, s, flow, n, c);
    // a Run-flow switch takes the tile whatever a tap put there
    const run = slot === runHost(b) ? runSwitches(b).find(holds(flowOf(b, "run"))) : undefined;
    let at = run ? run.tgt.slice(2) : from || slot;
    const seen = new Set();
    while (!seen.has(at)) {
      seen.add(at);
      const f = flowOf(b, at);
      const act = (f.nodes || []).find(holds(f));
      if (!act) break;
      at = act.tgt.slice(2);
    }
    return at;
  }

  // The group a slot draws at `c`: the one a tap switched it to for this tile (or for the run), else itself,
  // then whatever the map and run facts switch that to.
  function drawnGroup(b, s, slot, tile, c) {
    const sw = (s.flow || {}).switched || {};
    return stateGroup(b, s, slot, c || cursor(b, s, { tile }), sw[switchKey(slot, tile)] || sw[slot]);
  }

  // The groups a switch may draw in `slot`'s place: reached from it by switch actions. Those without a tile of
  // their own are drawn in the slot's tile (slotOf).
  function sharers(b, slot) {
    if (!placedGroups(b).has(slot)) return [];
    const seen = new Set([slot]), queue = [slot];
    const fromRun = slot === runHost(b) ? runSwitches(b) : [];
    for (let i = 0; i < queue.length; i++) {
      [...(flowOf(b, queue[i]).nodes || []), ...(i ? [] : fromRun)].forEach((n) => {
        const to = n.type === "act" && n.do === "switch" && (n.tgt || "").startsWith("g:") ? n.tgt.slice(2) : null;
        if (to && !seen.has(to) && M().group(b, to)) { seen.add(to); queue.push(to); }
      });
    }
    return queue.slice(1);
  }

  // { hidden, disabled } of a block: hidden from the start if the document says so, then what the active show/hide/enable/disable acts say.
  function blockState(b, s, id, c) {
    const el = M().block(b, id);
    let hidden = !!(el && el.start_hidden);
    let disabled = false;
    allActs(b).forEach(({ f, act }) => {
      if (act.tgt !== `b:${id}` || !["show", "hide", "enable", "disable"].includes(act.do) || !active(b, s, f, act, c)) return;
      if (act.do === "show") hidden = false;
      if (act.do === "hide") hidden = true;
      if (act.do === "disable") disabled = true;
      if (act.do === "enable") disabled = false;
    });
    return { hidden, disabled };
  }

  // The groups the Run flow shows for the open tile `key`: [{ slot, group }] (the one a switch drew).
  function tileSlots(b, s, key) {
    if (!key) return [];
    const c = cursor(b, s, { tile: key });
    const out = [];
    b.screen.groups.forEach((g) => {
      if (repeatOf(b, g) !== "tile" || slotOf(b, g.id) !== g.id || !runShows(b, s, g.id, c)) return;
      const drawn = M().group(b, drawnGroup(b, s, g.id, key));
      if (drawn) out.push({ slot: g.id, group: drawn });
    });
    return out;
  }

  // The tile groups the judge sees for the open tile `key`: [{ slot, group, blocks }], each shown by the
  // Run flow for this tile and holding at least one visible block.
  function tileGroups(b, s, key) {
    const c = cursor(b, s, { tile: key });
    return tileSlots(b, s, key)
      .map((t) => ({ ...t, blocks: t.group.members.filter((m) => !blockState(b, s, m, c).hidden) }))
      .filter((t) => t.blocks.length);
  }

  // The stretches a group shows in, for the Review page (all of them unless a flow says otherwise).
  function roundsShown(b, s, g) {
    const all = M().rounds(b);
    return all.filter((r) => runShows(b, s, g.id, { round: r, tile: null }));
  }

  // --- what a tap makes the page do ------------------------------------------------------------------------

  // The blocks whose answer an act listens to (the sources upstream of it).
  function upBlocks(f, id, seen, out) {
    seen = seen || new Set();
    out = out || new Set();
    if (seen.has(id)) return out;
    seen.add(id);
    ins(f, id).forEach((n) => {
      if (n.type === "src" && n.key === "answer" && n.block) out.add(n.block);
      upBlocks(f, n.id, seen, out);
    });
    return out;
  }

  const stateCopy = (s) => ({ ...s, controls: M().copy(s.controls || {}), inputs: M().copy(s.inputs || {}), flow: M().copy(s.flow || {}) });

  // The tap on block `id` changed the state by `change` (or pressed a button): the edits the screen events
  // (advance, back, switch) it triggers add. Returns { edits, label, strip, toast } or null.
  function reaction(b, s, change, id, c) {
    const after = stateCopy(s);
    (change ? change.edits : []).forEach((e) => M().set(after, e.path, e.to));
    const rounds = M().rounds(b);
    let round = c.round;
    let strip = null, toast = null;
    const edits = [];
    allActs(b).filter(({ act }) => EVENT.includes(act.do)).forEach(({ key, f, act }) => {
      // A switch reads the answer on the stretch it was tapped on, also when an advance of the same tap left it.
      if (!upBlocks(f, act.id).has(id) || !active(b, after, f, act, act.do === "switch" ? c : { ...c, round })) return;
      if (act.do === "advance" || act.do === "back") {
        const at = rounds.findIndex((r) => r.id === (round && round.id));
        const to = rounds[at + (act.do === "advance" ? 1 : -1)];
        if (at < 0 || !to) {
          if (act.do === "advance") toast = "This is the last stretch.";
          return;
        }
        if (act.do === "advance") strip = `Stretch ${at + 1} closed`;
        edits.push({ path: ["flow", "round"], to: to.id });
        round = to;
      } else {
        const slot = slotOf(b, key);
        const to = (act.tgt || "").slice(2);
        const k = switchKey(slot, act.scope === "run" ? null : c.tile);
        const g = M().group(b, to);
        edits.push({ path: ["flow", "switched", k], to: to === slot ? null : to });
        toast = to === slot ? null : `Switched ${act.scope === "run" ? "the run" : "this tile"} to ${g ? g.label : to}`;
      }
    });
    return edits.length || toast ? { edits, strip, toast } : null;
  }

  // `change` (a Model change or null) with the edits the flows add for block `id`; the label stays the
  // change's own (or the button's), so one tap is one entry in the log and one Undo.
  function withReaction(b, s, change, id, c, label) {
    const r = reaction(b, s, change, id, c);
    if (!r) return { change, strip: null, toast: null };
    const edits = [...(change ? change.edits : []), ...r.edits];
    return { change: edits.length ? { label: change ? change.label : label, edits } : null, strip: r.strip, toast: r.toast };
  }

  // Back to the group a tile was switched from: the change that clears the switch.
  function unswitch(b, s, slot, tile) {
    const sw = (s.flow || {}).switched || {};
    const key = sw[switchKey(slot, tile)] != null ? switchKey(slot, tile) : sw[slot] != null ? slot : null;
    if (!key) return null;
    const g = M().group(b, slot);
    return { label: `Back to ${g ? g.label : slot}`, edits: [{ path: ["flow", "switched", key], to: null }] };
  }

  // Rebuilds state.flow from the events of a log (a reload): the sets under "flow", in order.
  function restore(state) {
    state.flow = {};
    (state.events || []).forEach((e) => (e.sets || (e.set ? [e.set] : [])).forEach((x) => {
      if (x.path && x.path[0] === "flow") M().set(state, x.path, x.to);
    }));
    return state.flow;
  }

  // --- score rules: EXPR ----------------------------------------------------------------------------------
  // rescue/judge/controls.py (evaluate, derive, resolve) is the server's copy of this; both are held to
  // rescue/tests/fixtures/judge_controls.json (flow_cases).

  // Whether EXPR = {is: SRC, value} | {cmp: SRC, op, n} | {all: [...]} | {any: [...]} | {not: EXPR}
  // holds, `read(SRC)` giving each source's value ("yes", "no", a word or a number; undefined: none). A source
  // without a value makes is and cmp false.
  function expr(e, read) {
    if (e.is) { const v = read(e.is); return v != null && v === e.value; }
    if (e.cmp) {
      const v = read(e.cmp);
      if (!Number.isInteger(v)) return false;
      return { "<": v < e.n, "≤": v <= e.n, "=": v === e.n, "≥": v >= e.n, ">": v > e.n }[e.op];
    }
    if (e.all) return e.all.every((x) => expr(x, read));
    if (e.any) return e.any.some((x) => expr(x, read));
    return !expr(e.not, read);
  }

  const yn = (v) => (v ? "yes" : "no");
  const answersIn = (e, out) => {
    out = out || [];
    [e.is, e.cmp].forEach((src) => { if (src && src.answer != null) out.push(src.answer); });
    (e.all || e.any || []).forEach((x) => answersIn(x, out));
    if (e.not) answersIn(e.not, out);
    return out;
  };

  // The competition round number of the run ("Round 2" -> 2).
  const roundNo = (b) => Number(/\d+/.exec(((b.run || {}).round) || "")) || 1;

  // Whether a row's entry holds anything: a tap taken back (false, 0, "", {}, or an object of only those) does not.
  const filled = (v) => (v && typeof v === "object" ? Object.values(v).some(filled) : v != null && v !== false && v !== 0 && v !== "");

  // Which side of each time-left comparison of the flows and the score rules the run is on: the page
  // draws again (and asks for the score) when this changes.
  function timeSignature(b, s, now) {
    const left = b.limit == null ? undefined : Math.max(0, b.limit - secondsIn(s, now));
    const out = [];
    const test = (e) => {
      if (!e) return;
      if (e.cmp && e.cmp.run === "left") out.push(expr(e, () => left));
      (e.all || e.any || []).forEach(test);
      test(e.not);
    };
    Object.values(flowsOf(b)).forEach((f) => (f.nodes || []).forEach((n) => {
      if (n.type === "cmp" && ins(f, n.id).some((x) => x.type === "src" && x.key === "r_left")) test({ cmp: { run: "left" }, op: n.op, n: Number(n.n) });
    }));
    (b.score_rules || []).forEach((rule) => test(rule.if));
    return out.join();
  }

  // The rows a score rule of `scope` runs for: the run, each stretch, each tile the judge entered rows for
  // (or answered a tile question on).
  function rowsOf(b, s, scope, o) {
    const number = o.roundNo != null ? o.roundNo : roundNo(b);
    if (scope === "run") return [{ scope, number }];
    if (scope === "stretch") {
      const all = M().rounds(b);
      return all.map((r, i) => ({ scope, round: r, number, last: i === all.length - 1 }));
    }
    const entered = o.entered || M().mapRows(b).filter((row) => row.tile && filled(M().rowEntry(s, row))).map((row) => row.tile);
    const answered = Object.keys(b.controls).filter((id) => b.controls[id].per === "tile").flatMap((id) => Object.keys((s.controls || {})[id] || {}).filter((k) => s.controls[id][k] != null));
    return [...new Set([...entered, ...answered])].map((tile) => ({ scope, tile, number }));
  }

  // `read` of a score rule's sources at `row`: { answer: control id } at the row the control lives on,
  // { map: zone|last|victims|kind|linear }, { run: clock|left|round }.
  function reader(b, s, row, o) {
    return (src) => {
      const [group, name] = Object.entries(src)[0];
      if (group === "answer") {
        const per = (b.controls[name] || {}).per;
        const at = per === "round" ? (row.round && row.round.id) : per === "tile" ? row.tile : "run";
        const v = at != null ? M().controlValue(s, name, at) : undefined;
        return v == null ? undefined : yn(v);
      }
      switch (name) {
        case "zone": return row.scope === "stretch" ? yn(!!row.round.zone) : undefined;
        case "has_zone": return yn(M().rounds(b).some((r) => r.zone));
        case "last": return row.scope === "stretch" ? yn(row.last) : undefined;
        case "victims": return ((b.map && b.map.facts) || {}).victims || 0;
        case "kind": case "linear": return row.tile != null ? tileFact(b, row.tile, name) : undefined;
        case "clock": return yn(o.clockRunning !== undefined ? o.clockRunning : !!(s.clock || {}).started_ms && (s.clock || {}).seconds == null);
        // as the server reads it (controls.time_left): the whole limit until the run has ended
        case "left": return o.timeLeft !== undefined ? o.timeLeft : b.limit == null ? undefined : Math.max(0, b.limit - ((s.clock || {}).seconds || 0));
        default: return row.number;
      }
    };
  }

  // What the rule set's score rules do to the entry `key` = [input, row id, field]: { set, atLeast, add } or null.
  // `tile`: the tile the entry's row is on (the rules of the tile scope reach it). `o`: { now, timeLeft,
  // roundNo, entered } to fix what the run does not tell. The browser's copy of controls.derive + _slot_for.
  function ruleEffects(b, s, key, tile, o) {
    o = o || {};
    const rules = b.score_rules || [];
    const own = { add: 0 }, onTile = { add: 0 };
    let ownHit = false, tileHit = false;
    const fired = [];
    rules.forEach((rule) => {
      const field = rule.field || null;
      if (rule.input !== key[0] || field !== (key[2] || null)) return;
      rowsOf(b, s, rule.scope, o).forEach((row) => {
        if (!expr(rule.if, reader(b, s, row, o))) return;
        const at = row.scope === "stretch" ? row.round.id : row.tile;
        const into = !field || at === key[1] ? own : tile != null && at === tile && field ? onTile : null;
        if (!into) return;
        if (into === own) ownHit = true; else tileHit = true;
        fired.push(rule);
        if (rule.op === "add") into.add += rule.n;
        else if (rule.op === "at_least") into.atLeast = Math.max(into.atLeast == null ? rule.value : into.atLeast, rule.value);
        else into.set = rule.value;
      });
    });
    if (!ownHit && !tileHit) return null;
    // `by`: the control whose answer the rule behind the effect on show reads (null: none).
    const told = (fx) => {
      const rule = fired.find((x) => (fx.set != null ? x.op === "set" && x.value === fx.set
        : fx.atLeast != null ? x.op === "at_least" && x.value === fx.atLeast : x.op === "add") && answersIn(x.if).length);
      return { ...fx, by: rule ? answersIn(rule.if)[0] : null };
    };
    if (!tileHit || !ownHit) return told(ownHit ? own : onTile);
    const joined = { add: own.add + onTile.add };
    if (own.atLeast != null || onTile.atLeast != null) joined.atLeast = Math.max(own.atLeast == null ? onTile.atLeast : own.atLeast, onTile.atLeast == null ? own.atLeast : onTile.atLeast);
    if (own.set != null || onTile.set != null) joined.set = onTile.set != null ? onTile.set : own.set;
    return told(joined);
  }

  // The effect on an element's number, for the page: { set, atLeast, add, by } (null: none), `by` the control
  // whose answer a rule of the effect reads (the answer the judge may clear).
  function scoreEffect(b, s, el, r, o) {
    const link = el.link || {};
    if (!(b.score_rules || []).length || !link.input) return null;
    let key = link.field ? (r && r.input ? [link.input, r.id, link.field] : null) : [link.input, null, null];
    let tile = null;
    if (link.field && r && r.tile) {
      const path = M().elementPath(b, el, r);
      key = path ? [link.input, path[2], link.field] : null;
      tile = r.id;
    }
    if (!key) return null;
    const fx = ruleEffects(b, s, key, tile, o);
    if (!fx) return null;
    return { set: fx.set == null ? null : fx.set, atLeast: fx.atLeast == null ? null : fx.atLeast, add: fx.add, by: fx.by };
  }

  // What the answers `values` ({ control: { row: bool } }) and the score rules do to the entry `key` =
  // [input, row id, field] in the run `context` ({ rounds: [{ id, zone }], victims, tiles, entered, raw: {
  // round_name, limit, clock_seconds, clock_running } }): { set, atLeast, add } or null. The call the parity
  // test makes: the controls' own `when` rules and the score rules, as the server's controls.derive +
  // _slot_for, from the raw facts of the run (round number, time left and the clock as the server derives them).
  function effectOn(b, values, context, key, tile) {
    const x = context, raw = x.raw;
    const bb = {
      controls: b.controls, score_rules: b.score_rules, limit: raw.limit, run: { round: raw.round_name },
      map: { rounds: x.rounds.map((r) => ({ ...r, input: key[0] })), facts: { victims: x.victims }, tiles: x.tiles, rows: [] },
      inputs: { [key[0]]: { rows: "stretches", fields: key[2] ? { [key[2]]: {} } : {} } },
    };
    const s = { controls: values, clock: {} };
    const o = {
      roundNo: roundNo(bb), clockRunning: raw.clock_running, entered: x.entered,
      timeLeft: raw.limit == null ? undefined : Math.max(raw.limit - (raw.clock_seconds == null ? 0 : raw.clock_seconds), 0),
    };
    const row = bb.map.rounds.find((r) => r.id === key[1]);
    if (row && key[2]) return M().controlEffect(bb, s, { link: { input: key[0], field: key[2] } }, row, o);
    return ruleEffects(bb, s, key, tile, o);
  }

  // The "row id.field" entries the blocks of the open tile `key`'s groups edit (the one row each resolves to): the
  // tile's list leaves those numbers to the blocks, also while a flow hides one, and keeps its own stepper for
  // every other row.
  function tileFields(b, s, key) {
    const out = new Set();
    tileSlots(b, s, key).forEach((t) => t.group.members.forEach((id) => {
      const el = M().block(b, id);
      const path = el && el.link && el.link.field ? M().elementPath(b, el, { id: key, tile: true }) : null;
      if (path) out.add(`${path[2]}.${path[3]}`);
    }));
    return out;
  }

  // The control whose answer made an advance act run on stretch `r` (the number is final there), or null.
  function closedBy(b, s, r) {
    if (!r) return null;
    const c = cursor(b, s, { round: r });
    for (const { f, act } of allActs(b)) {
      if (act.do !== "advance" || !active(b, s, f, act, c)) continue;
      for (const id of upBlocks(f, act.id)) {
        const el = M().block(b, id);
        if (el && el.link && el.link.control) return el.link.control;
      }
    }
    return null;
  }

  J.Flow = {
    flowOf, ins, ev, active, cursor, facts, answer,
    repeatOf, runShows, showActs, slotOf, placedGroups, sharers, stateGroup, drawnGroup, switchKey, blockState, tileGroups, roundsShown,
    withReaction, unswitch, restore, ruleEffects, scoreEffect, effectOn, closedBy, tileFields, timeSignature,
  };
})(window);
