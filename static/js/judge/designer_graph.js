/* The judge screen designer, Conditions tab: the graph and what it means. No DOM.
 *
 * The graph is a view over the controls of the draft (`api.controls()`, the rule set's, D108); it
 * stores nothing of its own. Its columns are: block answer (`src`) -> is Yes / is No (`cond`) ->
 * action (`act`: Advance, Raise to at least N, Set to N, Add N) -> target (`tgt`: a rule input or
 * field). A chain that reaches from a block answer to an action (and its target) is *complete*: it is
 * one rule row of the control the block asks. An incomplete chain is only in the browser session; it
 * is never written to the controls.
 *
 * `G = {nodes, links, sig}`; nodes `{id, type, x, y, ...}`, links `{from, to}`. `ctx = {api, doc,
 * controls, data}` as in the Blocks tab. Node fields: src `{block, cid}`, cond `{is}`, act `{op, n}`,
 * tgt `{target}` (D.Rules.targetKey). */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var O = D.BlockOps, R = D.Rules;

  var COL_X = { src: 10, cond: 200, act: 390, tgt: 640 };
  var ROW_H = 130;
  var NEXT = { src: "cond", cond: "act", act: "tgt" };
  var OPS = [["advance", "Advance"], ["at_least", "Raise to at least N"], ["set", "Set to N"], ["add", "Add N"]];
  var seq = 0;

  function node(G, id) { return G.nodes.filter(function (n) { return n.id === id; })[0] || null; }
  function from(G, id, type) {
    var l = G.links.filter(function (k) { return k.to === id && node(G, k.from) && node(G, k.from).type === type; })[0];
    return l ? node(G, l.from) : null;
  }
  function to(G, id, type) {
    return G.links.filter(function (k) { return k.from === id && node(G, k.to) && node(G, k.to).type === type; }).map(function (k) { return node(G, k.to); });
  }

  // --- reading the draft --------------------------------------------------------------------------

  // What a block-answer node stands for: {block, cid, pending, bad, label}, or null when both its
  // block and control are gone. `pending`: a block that is not a question yet (it becomes one when
  // the first complete rule is written); `bad`: a block linked to an input, which a rule cannot ask.
  function resolve(ctx, n) {
    var b = n.block ? O.block(ctx.doc, n.block) : null, cid;
    if (b) {
      cid = b.link && b.link.control && ctx.controls[b.link.control] ? b.link.control : null;
      return { block: b, cid: cid, pending: !cid && !b.link, bad: !cid && !!b.link, label: b.label || "Untitled block" };
    }
    if (n.cid && ctx.controls[n.cid]) return { block: null, cid: n.cid, pending: false, bad: false, label: ctx.controls[n.cid].label };
    return null;
  }

  // The key rules of a node are written under: the control's id, or "+<block id>" for a pending one.
  function keyOf(r) { return r.cid || "+" + r.block.id; }

  // The server decides a new question's `per` from where its block sits (clean_controls) and keeps an old one's:
  // its last answer is the truth, ours is a guess until it comes.
  function servedOf(ctx, r) { return (r.cid && ctx.data.bundle.controls && ctx.data.bundle.controls[r.cid]) || null; }

  function perOf(ctx, r) {
    var served = servedOf(ctx, r);
    return served ? served.per : r.cid ? ctx.controls[r.cid].per : O.inferPer(ctx.doc, r.block.id);
  }

  // A stored row the graph cannot draw (its target is not in `rule_targets`: a derived input, a list
  // field a map fills). The server accepts it, so a rewrite of the question's rules keeps it.
  function unresolved(ctx, row) {
    return row.op !== "advance" && !R.findTarget(ctx.data.rule_targets, R.targetKey(row));
  }

  // The unresolved rows of a control, as sentences for "Kept as saved".
  function keptText(ctx, cid) {
    var OP = { at_least: "Raise {t} to at least {n}", set: "Set {t} to {n}", add: "Add {n} to {t}" };
    return ((ctx.controls[cid] || {}).rules || []).filter(function (r) { return unresolved(ctx, r); }).map(function (r) {
      return "When the answer is " + (r.is ? "Yes" : "No") + ": " + OP[r.op].replace("{t}", r.input + (r.field ? " · " + r.field : "")).replace("{n}", r.n);
    });
  }

  function targetOf(ctx, n) { return n.target ? R.findTarget(ctx.data.rule_targets, n.target) : null; }

  function targetLabel(t) { return t ? t.label : "…"; }

  function actText(ctx, G, a) {
    var t = to(G, a.id, "tgt")[0], tl = targetLabel(t && targetOf(ctx, t)), n = a.n === "" ? "…" : a.n;
    return a.op === "advance" ? "Advance to the next round"
      : a.op === "at_least" ? "Raise " + tl + " to at least " + n
        : a.op === "set" ? "Set " + tl + " to " + n : "Add " + n + " to " + tl;
  }

  // What a node says on the canvas and in the inspector.
  function title(ctx, G, n) {
    var r, t;
    if (n.type === "src") return (r = resolve(ctx, n)) ? r.label : "Pick a block";
    if (n.type === "cond") return "is " + (n.is ? "Yes" : "No");
    if (n.type === "act") return actText(ctx, G, n);
    t = targetOf(ctx, n);
    return t ? t.label : "Pick a target";
  }

  // The block a rule input is linked to on the screen, if any.
  function blockFor(ctx, t) {
    return t && ctx.doc.blocks.filter(function (b) { return b.link && b.link.input === t.input && (b.link.field || null) === (t.field || null); })[0] || null;
  }

  // Every action of the graph with what is missing to make it a rule: {act, cond, src, tgt, r, row,
  // problem}. `row` is the rule it writes, only when `problem` is "".
  function chains(ctx, G) {
    return G.nodes.filter(function (n) { return n.type === "act"; }).map(function (a) {
      var cond = from(G, a.id, "cond"), src = cond && from(G, cond.id, "src"), tgt = to(G, a.id, "tgt")[0] || null;
      var c = { act: a, cond: cond, src: src, tgt: tgt, r: src ? resolve(ctx, src) : null, row: null, problem: "" };
      var row, t;
      if (!cond) c.problem = "Connect it to a condition.";
      else if (!src) c.problem = "Connect the condition to a block answer.";
      else if (!c.r) c.problem = "Pick a block for the block answer.";
      else if (c.r.bad) c.problem = "That block is linked to an input. Set its link to “Nothing (a question)” first.";
      else if (a.op !== "advance" && !tgt) c.problem = "Connect it to a target.";
      if (!c.problem) {
        row = { is: cond.is, op: a.op, input: "", field: null, n: "" };
        if (a.op !== "advance") {
          t = targetOf(ctx, tgt);
          row.n = a.n;
          if (t) { row.input = t.input; row.field = t.field || null; }
          c.problem = R.problem(row, ctx.data.rule_targets);
          if (!c.problem && t.per_round_only && perOf(ctx, c.r) !== "round") {
            c.problem = servedOf(ctx, c.r)
              ? "“" + c.r.label + "” is saved as asked once per run, so it cannot change a field of a stretch. Add a new question in a group repeated per stretch, or choose a count."
              : "“" + c.r.label + "” is asked once per run, so it cannot change a field of a stretch. Put its block in a group repeated per stretch, or choose a count.";
          }
        }
        if (!c.problem) c.row = row;
      }
      return c;
    });
  }

  // The rule rows each control would have, from the complete chains: {key: ["is|op|input|field|n", ...]}.
  function desired(ctx, G) {
    var out = {};
    chains(ctx, G).forEach(function (c) {
      if (!c.row) return;
      (out[keyOf(c.r)] = out[keyOf(c.r)] || []).push(c.row);
    });
    return out;
  }

  function sameRow(a, b) { return a.is === b.is && a.op === b.op && a.input === b.input && (a.field || null) === (b.field || null) && String(a.n) === String(b.n); }
  function sameRows(a, b) { return a.length === b.length && a.every(function (r, i) { return sameRow(r, b[i]); }); }

  // The controls whose rules the change from `before` to `after` (two `desired` maps) alters.
  function changedKeys(before, after) {
    var keys = {};
    Object.keys(before).concat(Object.keys(after)).forEach(function (k) {
      if (!sameRows(before[k] || [], after[k] || [])) keys[k] = true;
    });
    return Object.keys(keys);
  }

  // Write the rules of `keys` (inside `api.commit`): a pending block becomes the question of a new control.
  function write(ctx, G, keys, now) {
    keys.forEach(function (key) {
      var rows = (now[key] || []).map(function (r) { return Object.assign({ id: R.newId() }, r); }), b, cid = key;
      if (key.charAt(0) === "+") {
        b = O.block(ctx.doc, key.slice(1));
        O.applyLink(ctx, b, "none");
        cid = b.link.control;
      }
      ctx.controls[cid].rules = rows.concat(key.charAt(0) === "+" ? [] : ctx.controls[cid].rules.filter(function (r) { return unresolved(ctx, r); }));
    });
    G.sig = sigOf(ctx);
  }

  // The complete chains the controls do not have yet (a chain that became complete without a graph
  // edit: its block moved into a group repeated per stretch). Only adds: a rule the graph cannot
  // draw is never dropped.
  function missing(ctx, now) {
    var out = {};
    Object.keys(now).forEach(function (key) {
      var cur = key.charAt(0) === "+" || !ctx.controls[key] ? [] : ctx.controls[key].rules;
      var add = now[key].filter(function (r) { return !cur.some(function (c) { return sameRow(c, r); }); });
      if (add.length) out[key] = add;
    });
    return out;
  }

  function writeMissing(ctx, G, add) {
    Object.keys(add).forEach(function (key) {
      var b, cid = key;
      if (key.charAt(0) === "+") {
        b = O.block(ctx.doc, key.slice(1));
        O.applyLink(ctx, b, "none");
        cid = b.link.control;
      }
      ctx.controls[cid].rules = ctx.controls[cid].rules.concat(add[key].map(function (r) { return Object.assign({ id: R.newId() }, r); }));
    });
    G.sig = sigOf(ctx);
  }

  // What the controls and the questions are now: the graph is built again when it is not what it drew.
  function sigOf(ctx) {
    var o = {};
    Object.keys(ctx.controls).forEach(function (cid) {
      var c = ctx.controls[cid];
      o[cid] = [c.per, c.rules.map(function (r) { return [r.is, r.op, r.input, r.field, String(r.n)]; })];
    });
    return JSON.stringify([o, ctx.doc.blocks.filter(function (b) { return b.link && b.link.control; }).map(function (b) { return [b.id, b.link.control]; })]);
  }

  // --- building the graph -------------------------------------------------------------------------

  function newId() { seq += 1; return "x" + seq; }

  // A fresh node of `type` in its column, below what is there.
  function place(G, n) {
    var y = 20;
    G.nodes.forEach(function (o) { if (o.type === n.type) y = Math.max(y, o.y + ROW_H); });
    n.x = COL_X[n.type];
    n.y = y;
    return n;
  }

  // The graph of the draft's controls. `pos`: dragged positions by node id.
  function build(ctx, pos) {
    var G = { nodes: [], links: [], sig: sigOf(ctx) }, row = 0;
    Object.keys(ctx.controls).forEach(function (cid) {
      var c = ctx.controls[cid], b = ctx.doc.blocks.filter(function (x) { return x.link && x.link.control === cid; })[0], conds = {}, first = row, src;
      if (!c.rules.length && !b) return;
      src = { id: "s:" + cid, type: "src", cid: cid, block: b ? b.id : null, x: COL_X.src, y: first * ROW_H + 20 };
      G.nodes.push(src);
      c.rules.forEach(function (r, i) {
        if (unresolved(ctx, r)) return;
        var cId = "c:" + cid + ":" + (r.is ? "yes" : "no"), y = row * ROW_H + 20, a = { id: "a:" + cid + ":" + i, type: "act", op: r.op, n: r.op === "advance" ? "" : String(r.n), x: COL_X.act, y: y };
        if (!conds[cId]) {
          conds[cId] = true;
          G.nodes.push({ id: cId, type: "cond", is: !!r.is, x: COL_X.cond, y: y });
          G.links.push({ from: src.id, to: cId });
        }
        G.nodes.push(a);
        G.links.push({ from: cId, to: a.id });
        if (r.op !== "advance") {
          G.nodes.push({ id: "t:" + cid + ":" + i, type: "tgt", target: R.targetKey(r), x: COL_X.tgt, y: y });
          G.links.push({ from: a.id, to: "t:" + cid + ":" + i });
        }
        row += 1;
      });
      if (row === first) row += 1;
    });
    G.nodes.forEach(function (n) { if (pos[n.id]) { n.x = pos[n.id].x; n.y = pos[n.id].y; } });
    return G;
  }

  function sameNode(a, b) {
    return a.type === b.type && (a.type === "src" ? a.block === b.block && a.cid === b.cid : a.type === "cond" ? a.is === b.is
      : a.type === "act" ? a.op === b.op && a.n === b.n : a.target === b.target);
  }

  // The graph of the draft's controls again (they changed under it: Undo, another tab), keeping the
  // session's incomplete chains: nodes that are in no complete chain, minus loose copies of what the
  // controls draw now.
  function rebuild(ctx, G, pos) {
    var fresh = build(ctx, pos), inChain = {}, keep, links;
    chains(ctx, G).forEach(function (c) {
      if (!c.row) return;
      [c.act, c.cond, c.src, c.tgt].forEach(function (n) { if (n) inChain[n.id] = true; });
    });
    keep = G.nodes.filter(function (n) { return !inChain[n.id]; });
    links = G.links;
    for (var again = true; again;) {
      again = false;
      links = links.filter(function (l) { return keep.some(function (n) { return n.id === l.from; }) && keep.some(function (n) { return n.id === l.to; }); });
      keep = keep.filter(function (n) {
        var loose = !links.some(function (l) { return l.from === n.id || l.to === n.id; }) && fresh.nodes.some(function (f) { return sameNode(f, n); });
        if (loose) again = true;
        return !loose;
      });
    }
    fresh.nodes = fresh.nodes.concat(keep);
    fresh.links = fresh.links.concat(links);
    return fresh;
  }

  // A block answer whose block and control are both gone has nothing to show.
  function heal(ctx, G) {
    var gone = G.nodes.filter(function (n) { return n.type === "src" && !resolve(ctx, n); }).map(function (n) { return n.id; });
    if (!gone.length) return;
    G.nodes = G.nodes.filter(function (n) { return gone.indexOf(n.id) < 0; });
    G.links = G.links.filter(function (l) { return gone.indexOf(l.from) < 0 && gone.indexOf(l.to) < 0; });
  }

  // Yes/No blocks a rule may ask: the questions, and the blocks that are not linked yet.
  function sources(ctx) {
    return ctx.doc.blocks.filter(function (b) { return b.kind === "yesno" && (!b.link || (b.link.control && ctx.controls[b.link.control])); });
  }

  // --- changing it (session only; `write` puts the complete chains into the controls) -------------

  function addNode(ctx, G, type, spec) {
    var n = place(G, Object.assign({ id: newId(), type: type }, spec)), srcs;
    if (type === "src") { srcs = sources(ctx); n.block = srcs.length ? srcs[0].id : null; n.cid = null; }
    if (type === "act") n.n = spec.op === "advance" ? "" : spec.op === "add" ? "1" : "3";
    if (type === "tgt") n.target = "";
    G.nodes.push(n);
    return n;
  }

  function removeNode(G, id) {
    G.nodes = G.nodes.filter(function (n) { return n.id !== id; });
    G.links = G.links.filter(function (l) { return l.from !== id && l.to !== id; });
  }

  // Link `a` to `b`: a column to the next; a condition and an action have one input, an action one target.
  function connect(G, a, b) {
    var f = node(G, a), t = node(G, b);
    if (!f || !t || NEXT[f.type] !== t.type) return false;
    G.links = G.links.filter(function (l) {
      return !(l.to === b && t.type !== "tgt") && !(l.from === a && f.type === "act") && !(l.from === a && l.to === b);
    });
    G.links.push({ from: a, to: b });
    return true;
  }

  function disconnect(G, a, b) { G.links = G.links.filter(function (l) { return !(l.from === a && l.to === b); }); }

  // The "To do" rows for chains that are not complete.
  function todos(ctx, G) {
    return chains(ctx, G).filter(function (c) { return !c.row; }).map(function (c) {
      return { level: "todo", text: "Condition “" + actText(ctx, G, c.act) + "” is not complete. " + c.problem, sel: "node:" + c.act.id };
    });
  }

  D.Graph = {
    COL_X: COL_X, OPS: OPS, NEXT: NEXT,
    node: node, from: from, title: title, to: to, resolve: resolve, keptText: keptText, targetOf: targetOf, actText: actText, blockFor: blockFor, chains: chains,
    desired: desired, changedKeys: changedKeys, write: write, missing: missing, writeMissing: writeMissing, sigOf: sigOf, build: build, rebuild: rebuild, heal: heal,
    sources: sources, addNode: addNode, removeNode: removeNode, connect: connect, disconnect: disconnect, todos: todos,
  };
})();
