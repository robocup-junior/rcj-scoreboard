/* The judge screen designer, Flow tab: what a flow is and what can be done to it. No DOM.
 *
 * The flows live in the screen document (`doc.flows`, version 3): `flows.run` decides which groups the
 * judge sees (loops over the map's stretches or tiles, conditions on map and run facts) and
 * `flows[<group id>]` is what happens inside one group. A flow is `{nodes, links}`; a node is
 * `{id, type, x, y, ...}` (loop, src, cond, cmp, and, or, not, act), a link `{from, to}`.
 * Wiring is source -> logic -> action; a loop feeds actions directly. The server compiles the score
 * actions into the rule set and checks the graph (`api.data().checks`, `sel` = `node:<flow>:<node>`);
 * these functions only edit and describe. `c` is `{doc, data}` wherever words are made. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});

  var OVER = {
    stretches: "For each stretch of the route (from the map)",
    tiles: "For each tile the judge picks (from the map)",
    once: "Once for the whole run",
  };
  var UNTIL = { end: "the map has no more to go through", sign: "Check and sign is pressed", never: "never (no exit)" };
  var SCOPE = { stretch: "this stretch", tile: "this tile", run: "the whole run" };
  var ACTS = {
    show: ["Screen", "Show"], hide: ["Screen", "Hide"], enable: ["Screen", "Enable"], disable: ["Screen", "Disable"],
    switch: ["Screen", "Switch group"], advance: ["Screen", "Advance to next stretch"], back: ["Screen", "Go back one stretch"],
    set: ["Score", "Set … to N"], add: ["Score", "Add N to …"], raise: ["Score", "Raise … to at least N"],
  };
  var NODE_KIND = {
    loop: "Loop · from the map", src: "Source", cond: "Logic · is / is not", cmp: "Logic · compare",
    and: "Logic · and", or: "Logic · or", not: "Logic · not",
  };
  var COLOR = { loop: "#24527a", src: "#b54213", cond: "#8a5a00", cmp: "#8a5a00", and: "#8a5a00", or: "#8a5a00", not: "#8a5a00", act: "#15803d", score: "#4d0b18" };
  // What a node gives (OUT) and what it takes (IN): a loop gives the flow, a source a value, logic a truth.
  var OUT = { loop: "flow", src: "val", cond: "bool", cmp: "bool", and: "bool", or: "bool", not: "bool", act: null };
  var IN = { cond: ["val"], cmp: ["val"], and: ["bool"], or: ["bool"], not: ["bool"], act: ["bool", "flow"], src: [], loop: [] };
  var PORT_LABEL = { cond: "value", cmp: "value", and: "all", or: "any", not: "input", act: "when" };
  var OUT_LABEL = { loop: "each", src: "value" };

  // The sources the server offers (`flow_sources`); this table is only the fallback.
  var YESNO = [["yes", "Yes"], ["no", "No"]];
  var FALLBACK = {
    answer: { label: "Block answer", type: "enum", options: YESNO, cat: "Block" },
    m_kind: { label: "This tile's kind", type: "enum", options: [["normal", "Normal tile"], ["blue", "Blue tile"], ["black", "Black tile"]], cat: "Map fact (from the map)" },
    m_zone: { label: "This stretch holds the evacuation zone", type: "enum", options: YESNO, cat: "Map fact (from the map)" },
    m_victims: { label: "Number of victims on the map", type: "num", cat: "Map fact (from the map)" },
    m_linear: { label: "Tile is linear or floating", type: "enum", options: [["linear", "Linear"], ["floating", "Floating"]], cat: "Map fact (from the map)" },
    r_clock: { label: "Clock is running", type: "enum", options: YESNO, cat: "Run fact" },
    r_left: { label: "Time left (seconds)", type: "num", cat: "Run fact" },
    r_round: { label: "Round number", type: "num", cat: "Run fact" },
    r_last: { label: "This is the last stretch", type: "enum", options: YESNO, cat: "Run fact" },
  };

  function esc(s) { return window.RCJJudge.util.esc(s); }
  function sources(data) { return (data && data.flow_sources) || FALLBACK; }
  function isScore(d) { return d === "set" || d === "add" || d === "raise"; }

  // --- reading a flow ----------------------------------------------------------------------------

  function flowOf(doc, key) { return (doc.flows && doc.flows[key]) || { nodes: [], links: [] }; }
  function ensureFlow(doc, key) {
    if (!doc.flows) doc.flows = {};
    if (!doc.flows[key]) doc.flows[key] = { nodes: [], links: [] };
    return doc.flows[key];
  }
  function node(f, id) { return f.nodes.filter(function (n) { return n.id === id; })[0] || null; }
  function ins(f, id) {
    return f.links.filter(function (l) { return l.to === id; }).map(function (l) { return node(f, l.from); }).filter(Boolean);
  }
  function block(doc, id) { return doc.blocks.filter(function (b) { return b.id === id; })[0] || null; }
  function group(doc, id) { return doc.groups.filter(function (g) { return g.id === id; })[0] || null; }
  function groupOf(doc, bid) { return doc.groups.filter(function (g) { return g.members.indexOf(bid) >= 0; })[0] || null; }
  function flowKeys(doc) { return ["run"].concat(doc.groups.map(function (g) { return g.id; })); }
  function flowName(doc, key) { return key === "run" ? "Run flow" : "Group “" + ((group(doc, key) || {}).label || key) + "” flow"; }

  // The loop upstream of a node (the run flow's), or null.
  function upLoop(f, id, seen) {
    seen = seen || {};
    if (seen[id]) return null;
    seen[id] = true;
    var from = ins(f, id), i, r;
    for (i = 0; i < from.length; i++) {
      if (from[i].type === "loop") return from[i];
      r = upLoop(f, from[i].id, seen);
      if (r) return r;
    }
    return null;
  }

  // The groups with a tile on some page and device.
  function placedGroups(doc) {
    var out = {};
    Object.keys(doc.layouts || {}).forEach(function (p) {
      Object.keys(doc.layouts[p]).forEach(function (d) {
        doc.layouts[p][d].forEach(function (t) { if (t.ref.charAt(0) === "g") out[t.ref.slice(2)] = true; });
      });
    });
    return out;
  }

  // The group whose tile `gid` is drawn in: itself when it has a tile, else the group whose flow
  // switches to it (a group reached only by a switch takes that group's place).
  function rootSlot(doc, gid, depth) {
    var placed = placedGroups(doc), keys, i, f;
    if (placed[gid] || (depth || 0) > 6) return gid;
    keys = Object.keys(doc.flows || {});
    for (i = 0; i < keys.length; i++) {
      f = doc.flows[keys[i]];
      if (keys[i] !== "run" && f.nodes.some(function (n) { return n.type === "act" && n.do === "switch" && n.tgt === "g:" + gid; })) return rootSlot(doc, keys[i], (depth || 0) + 1);
    }
    return gid;
  }

  function showActs(doc, gid) {
    var rf = flowOf(doc, "run");
    gid = rootSlot(doc, gid);
    return rf.nodes.filter(function (n) { return n.type === "act" && n.do === "show" && n.tgt === "g:" + gid; });
  }

  // How often a group's tile repeats on the judge's page, read from the Run flow: "stretch" | "tile" |
  // "once" | "never" (no `show` reaches it).
  function repeatOf(doc, gid) {
    var rf = flowOf(doc, "run"), acts = showActs(doc, gid).filter(function (a) { return ins(rf, a.id).length; }), i, lp;
    if (!acts.length) return "never";
    for (i = 0; i < acts.length; i++) {
      lp = upLoop(rf, acts[i].id);
      if (lp) return { stretches: "stretch", tiles: "tile", once: "once" }[lp.over] || "once";
    }
    return "once";
  }

  // The `per` a control gets from the group its block sits in (the server derives the same).
  function perOf(doc, bid) {
    var g = groupOf(doc, bid), r = g && repeatOf(doc, g.id);
    return r === "stretch" ? "round" : r === "tile" ? "tile" : "run";
  }

  // --- words -------------------------------------------------------------------------------------

  function srcLabel(c, n, key) {
    var b, g;
    if (n.key === "answer") {
      b = block(c.doc, n.block);
      if (!b) return "Pick a block";
      g = groupOf(c.doc, b.id);
      return g && g.id !== key && key !== "run" ? g.label + " › " + b.label : b.label;
    }
    return (sources(c.data)[n.key] || { label: n.key }).label;
  }

  function condOptions(c, f, n) {
    var i = ins(f, n.id)[0], s = i && i.type === "src" && sources(c.data)[i.key];
    return (s && s.options) || YESNO;
  }
  function valLabel(c, f, n) {
    var o = condOptions(c, f, n).filter(function (x) { return x[0] === n.val; })[0];
    return o ? o[1] : n.val;
  }

  // The target of a score action by its ref (`b:<block>` or `i:<input>[.<field>]`) as the rules call it.
  function ruleTarget(c, ref) {
    var rest = ref.slice(2), dot = rest.indexOf("."), input = dot < 0 ? rest : rest.slice(0, dot), field = dot < 0 ? null : rest.slice(dot + 1);
    return (c.data.rule_targets || []).filter(function (t) { return t.input === input && (t.field || null) === field; })[0] || null;
  }
  function tgtName(c, ref) {
    var k, id, x;
    if (!ref) return "…";
    k = ref.charAt(0);
    id = ref.slice(2);
    if (k === "g") return (x = group(c.doc, id)) ? "group " + x.label : "…";
    if (k === "b") return (x = block(c.doc, id)) ? x.label : "…";
    if (k === "i") return (x = ruleTarget(c, ref)) ? x.label : "…";
    return "…";
  }

  function actText(c, a) {
    var t = tgtName(c, a.tgt), sc = SCOPE[a.scope] || "this stretch";
    switch (a.do) {
      case "show": return "Show " + t;
      case "hide": return "Hide " + t;
      case "enable": return "Enable " + t;
      case "disable": return "Disable " + t;
      case "switch": return "Switch " + (a.scope === "run" ? "the run" : "this tile") + " to " + t;
      case "advance": return "Advance to next stretch";
      case "back": return "Go back one stretch";
      case "set": return "Set " + t + " of " + sc + " to " + a.n;
      case "add": return "Add " + a.n + " to " + t + " of " + sc;
      case "raise": return "Raise " + t + " of " + sc + " to at least " + a.n;
    }
    return "?";
  }

  function exprText(c, f, n, key, depth) {
    var I, d = depth || 0, parts;
    if (!n || d > 8) return "…";
    I = ins(f, n.id)[0];
    switch (n.type) {
      case "loop": return OVER[n.over] || "…";
      case "src": return srcLabel(c, n, key);
      case "cond": return (I ? exprText(c, f, I, key, d + 1) : "…") + (n.op === "isnot" ? " is not " : " is ") + valLabel(c, f, n);
      case "cmp": return (I ? exprText(c, f, I, key, d + 1) : "…") + " " + n.op + " " + n.n;
      case "and": case "or":
        parts = ins(f, n.id).map(function (x) { return exprText(c, f, x, key, d + 1); });
        return parts.join(n.type === "and" ? " and " : " or ") || "…";
      case "not": return "not (" + (I ? exprText(c, f, I, key, d + 1) : "…") + ")";
    }
    return "…";
  }

  function nodeTitle(c, f, n, key) {
    switch (n.type) {
      case "loop": return OVER[n.over] || "Loop";
      case "src": return srcLabel(c, n, key);
      case "cond": return (n.op === "isnot" ? "is not " : "is ") + valLabel(c, f, n);
      case "cmp": return "compare " + n.op + " " + n.n;
      case "and": return "And";
      case "or": return "Or";
      case "not": return "Not";
      case "act": return actText(c, n);
    }
    return "?";
  }

  function kindText(n) {
    if (n.type === "act") return isScore(n.do) ? "Score action" : "Screen action";
    return NODE_KIND[n.type] + (n.type === "src" ? (n.key === "answer" ? " · block answer" : /^m_/.test(n.key) ? " · map fact" : " · run fact") : "");
  }

  function colorOf(n) { return n.type === "act" && isScore(n.do) ? COLOR.score : COLOR[n.type]; }

  // "When <expression> → <action>" for every action of a group's flow: what the group does, in words.
  function ruleSentences(c, key) {
    var f = flowOf(c.doc, key);
    return f.nodes.filter(function (n) { return n.type === "act"; }).map(function (a) {
      var from = ins(f, a.id), act = actText(c, a), low = act.charAt(0).toLowerCase() + act.slice(1);
      return {
        id: a.id, score: isScore(a.do),
        text: from.length ? from.map(function (x) { return "When " + exprText(c, f, x, key) + " → " + low; }).join("; ") : act + " · no condition yet",
      };
    });
  }

  // The words for how a group is shown ("each stretch of the route", "once per tile · when …") and
  // the Run flow node to select; `never` when no `show` reaches it.
  function whenInfo(c, gid) {
    var rf = flowOf(c.doc, "run"), acts = showActs(c.doc, gid), parts;
    if (!acts.length || !acts.some(function (a) { return ins(rf, a.id).length; })) return { never: true, text: "never (the Run flow does not show it)", node: acts[0] ? acts[0].id : null, cond: false };
    parts = [];
    acts.forEach(function (a) {
      ins(rf, a.id).forEach(function (x) {
        parts.push(x.type === "loop" ? (OVER[x.over] || "").replace(/^For /, "").replace(/^Once for/, "once for") : exprText(c, rf, x, "run"));
      });
    });
    return {
      never: false, text: parts.join(" or "), node: acts[0].id,
      cond: !acts.every(function (a) { return ins(rf, a.id).every(function (x) { return x.type === "loop"; }); }),
    };
  }
  var REPEAT_WORDS = { stretch: "Once per stretch", tile: "Once per tile", once: "Once", never: "Not shown" };

  // --- linking -----------------------------------------------------------------------------------

  function srcKind(c, n) { var s = n && n.type === "src" && sources(c.data)[n.key]; return s ? s.type : null; }

  function canLink(c, a, b) {
    if (!OUT[a.type] || a === b) return false;
    if (IN[b.type].indexOf(OUT[a.type]) < 0) return false;
    if (a.type === "src" && b.type === "cond" && srcKind(c, a) !== "enum") return false;
    if (a.type === "src" && b.type === "cmp" && srcKind(c, a) !== "num") return false;
    return true;
  }

  function whyNot(a) {
    if (a.type === "loop") return "A loop connects to an action.";
    if (a.type === "src") return "A source connects to a logic node: is / is not for a choice, compare for a number.";
    if (a.type === "act") return "An action has nothing to connect to.";
    return "A logic node connects to another logic node (and, or, not) or to an action.";
  }

  // --- changing a flow (call inside api.commit) --------------------------------------------------

  function usedIds(doc) {
    var used = {};
    Object.keys(doc.flows || {}).forEach(function (k) { doc.flows[k].nodes.forEach(function (n) { used[n.id] = true; }); });
    return used;
  }
  // A score action is shared by every stage on the rule set, and so are the conditions that feed it: two
  // stages add nodes on their own, so a new node's id is a letter and six random base36 characters
  // (`s…` for a score action, `n…` for the rest), never a counter.
  function newNodeId(doc, score) {
    var used = usedIds(doc), id;
    do {
      id = score ? "s" : "n";
      while (id.length < 7) id += Math.floor(Math.random() * 36).toString(36);
    } while (used[id]);
    return id;
  }

  // The other stages that score with this rule set (names): what a change to a score action reaches.
  function sharedWith(data) { return (data && data.shared_with) || []; }
  function sharedText(data) {
    var names = sharedWith(data);
    return names.length ? "Shared with: " + names.join(", ") + ". Changing this changes it for them too." : "";
  }
  // How many score actions `fn(copy)` takes out of the draft (it runs on a copy; the draft stays).
  function scoreActsLost(doc, fn) {
    var copy = { blocks: doc.blocks, groups: doc.groups, flows: JSON.parse(JSON.stringify(doc.flows || {})) };
    function count(d) {
      var n = 0;
      Object.keys(d.flows || {}).forEach(function (k) { d.flows[k].nodes.forEach(function (x) { if (x.type === "act" && isScore(x.do)) n += 1; }); });
      return n;
    }
    var before = count(copy);
    fn(copy);
    return before - count(copy);
  }

  function firstOf(list) { return list[0] ? list[0].id : ""; }

  // The blocks an `answer` source may read: questions and ticks the judge answers, and screen buttons.
  function answerBlocks(doc) {
    return doc.blocks.filter(function (b) { return b.kind === "yesno" || b.kind === "checkbox" || b.kind === "button"; });
  }
  function scoreBlocks(doc) { return doc.blocks.filter(function (b) { return b.kind === "counter"; }); }

  // The rule target a score action's target ref names (a block: the input it is linked to).
  function targetInfo(c, ref) {
    var b, l;
    if (!ref) return null;
    if (ref.charAt(0) === "i") return ruleTarget(c, ref);
    if (ref.charAt(0) !== "b" || !(b = block(c.doc, ref.slice(2))) || !(l = b.link) || !l.input) return null;
    return (c.data.rule_targets || []).filter(function (t) { return t.input === l.input && (t.field || null) === (l.field || null); })[0] || null;
  }

  // The scopes a score action on this target may have (the server's layout check): a field of a
  // stretch list is read per stretch, a field of a list of tiles per tile, a count once per run or once
  // per tile it holds on. A target the rules do not name takes any.
  function scopesFor(c, ref) {
    var t = targetInfo(c, ref);
    if (!t) return ["stretch", "tile", "run"];
    if (t.scopes) return t.scopes;
    if (t.field || t.per_round_only) return t.round ? ["stretch"] : ["tile"];
    return ["run", "tile"];
  }

  // Make a node's fields agree with its type and action (new ones get a default target).
  function fixNode(doc, n, data) {
    var d, t;
    if (n.type === "src") {
      if (n.key === "answer") { if (!block(doc, n.block)) n.block = firstOf(answerBlocks(doc)); } else delete n.block;
    }
    if (n.type === "cond") { if (!n.op) n.op = "is"; }
    if (n.type !== "act") return;
    d = n.do;
    if (d === "show" || d === "hide") { if (!/^[bg]:/.test(n.tgt || "")) n.tgt = "g:" + firstOf(doc.groups); delete n.scope; delete n.n; }
    else if (d === "enable" || d === "disable") { if (!/^b:/.test(n.tgt || "")) n.tgt = "b:" + firstOf(doc.blocks.filter(function (b) { return b.kind !== "text"; })); delete n.scope; delete n.n; }
    else if (d === "switch") { if (!/^g:/.test(n.tgt || "")) n.tgt = "g:" + firstOf(doc.groups); if (n.scope !== "tile" && n.scope !== "run") n.scope = "tile"; delete n.n; }
    else if (isScore(d)) {
      if (!/^[bi]:/.test(n.tgt || "")) {
        t = scoreBlocks(doc)[0];
        n.tgt = t ? "b:" + t.id : (data && data.rule_targets && data.rule_targets[0] ? "i:" + data.rule_targets[0].input + (data.rule_targets[0].field ? "." + data.rule_targets[0].field : "") : "");
      }
      var ok = scopesFor({ doc: doc, data: data || {} }, n.tgt);
      if (ok.indexOf(n.scope) < 0) n.scope = ok[0];
      if (n.n == null || n.n === "") n.n = 3;
    } else { delete n.tgt; delete n.scope; delete n.n; }
  }

  // After a source or block change a condition's value may no longer be one of the options.
  function fixConds(c, f) {
    f.nodes.forEach(function (z) {
      if (z.type !== "cond") return;
      var opts = condOptions(c, f, z);
      if (!opts.some(function (o) { return o[0] === z.val; })) z.val = opts[0][0];
    });
  }

  var COLUMN = { loop: 10, src: 10, cond: 250, cmp: 250, and: 250, or: 250, not: 250, act: 500 };
  // A free spot in the node's column (from `top` down: the part of the canvas on show), so a new node
  // never lands on another one.
  function place(f, type, top) {
    var x = COLUMN[type], y = Math.max(20, top || 0);
    while (f.nodes.some(function (z) { return Math.abs(z.x - x) < 140 && Math.abs(z.y - y) < 120; })) y += 40;
    return { x: x, y: y };
  }

  function addNode(c, key, spec, top) {
    var f = ensureFlow(c.doc, key), n = Object.assign({ id: newNodeId(c.doc, spec.type === "act" && isScore(spec.do)), type: spec.type }, spec, place(f, spec.type, top));
    if (n.type === "src" && n.key === "answer") {
      var g = key === "run" ? null : group(c.doc, key), own = answerBlocks(c.doc).filter(function (b) { return !g || g.members.indexOf(b.id) >= 0; });
      if (spec.other) own = answerBlocks(c.doc).filter(function (b) { return g && g.members.indexOf(b.id) < 0; });
      delete n.other;
      n.block = (own[0] || {}).id;
    }
    fixNode(c.doc, n, c.data);
    if (n.type === "cond" && !n.val) n.val = condOptions(c, f, n)[0][0];
    f.nodes.push(n);
    return n;
  }

  function connect(c, key, from, to) {
    var f = ensureFlow(c.doc, key), a = node(f, from), b = node(f, to);
    if (!a || !b || !canLink(c, a, b)) return false;
    if (f.links.some(function (l) { return l.from === from && l.to === to; })) return false;
    if (b.type === "cond" || b.type === "cmp" || b.type === "not") f.links = f.links.filter(function (l) { return l.to !== to; });
    f.links.push({ from: from, to: to });
    if (b.type === "cond") { var opts = condOptions(c, f, b); if (!opts.some(function (o) { return o[0] === b.val; })) b.val = opts[0][0]; }
    if (b.type === "cmp" && (b.n == null || b.n === "")) b.n = 1;
    return true;
  }

  function disconnect(f, from, to) {
    f.links = f.links.filter(function (l) { return !(l.from === from && l.to === to); });
  }

  // The nodes of a template that its rule set owns: score actions and everything upstream of them
  // (they decide when a score rule runs). `{node id: true}`.
  function lockedSet(f) {
    var out = {};
    function up(id) {
      if (out[id]) return;
      out[id] = true;
      f.links.forEach(function (l) { if (l.to === id) up(l.from); });
    }
    f.nodes.forEach(function (n) { if (n.type === "act" && isScore(n.do)) up(n.id); });
    return out;
  }

  function removeNode(f, id) {
    f.nodes = f.nodes.filter(function (n) { return n.id !== id; });
    f.links = f.links.filter(function (l) { return l.from !== id && l.to !== id; });
  }

  // Nodes that read or change a block (or a group) go with it: a flow never points at nothing.
  function removeRefs(doc, test) {
    Object.keys(doc.flows || {}).forEach(function (k) {
      var f = doc.flows[k], gone = f.nodes.filter(test).map(function (n) { return n.id; });
      f.nodes = f.nodes.filter(function (n) { return gone.indexOf(n.id) < 0; });
      f.links = f.links.filter(function (l) { return gone.indexOf(l.from) < 0 && gone.indexOf(l.to) < 0; });
    });
  }
  function removeBlockRefs(doc, bid) {
    removeRefs(doc, function (n) { return (n.type === "src" && n.key === "answer" && n.block === bid) || (n.type === "act" && n.tgt === "b:" + bid); });
  }
  function removeGroupRefs(doc, gid) {
    removeRefs(doc, function (n) { return n.type === "act" && n.tgt === "g:" + gid; });
    if (doc.flows) delete doc.flows[gid];
  }
  // How many nodes read or change a block: what deleting it takes with it.
  function usesOfBlock(doc, bid) {
    var n = 0;
    Object.keys(doc.flows || {}).forEach(function (k) {
      doc.flows[k].nodes.forEach(function (x) {
        if ((x.type === "src" && x.key === "answer" && x.block === bid) || (x.type === "act" && x.tgt === "b:" + bid)) n += 1;
      });
    });
    return n;
  }
  function usesOfGroup(doc, gid) { return (doc.flows && doc.flows[gid] ? doc.flows[gid].nodes.length : 0); }

  // --- the palette -------------------------------------------------------------------------------

  // [title, color, [[label, spec]]]; `spec.type` names the node type. Score actions are the last group.
  function palette() {
    return [
      ["Loop · the Run flow's start", COLOR.loop, "run", [["+ Loop over the map", { type: "loop", over: "stretches", until: "end" }]]],
      ["Sources", COLOR.src, "", [
        ["+ Block answer", { type: "src", key: "answer" }], ["+ Answer in another group", { type: "src", key: "answer", other: true }],
        ["+ This tile's kind", { type: "src", key: "m_kind" }], ["+ Stretch holds the zone", { type: "src", key: "m_zone" }],
        ["+ Victims on the map", { type: "src", key: "m_victims" }], ["+ Tile is linear / floating", { type: "src", key: "m_linear" }],
        ["+ Clock running", { type: "src", key: "r_clock" }], ["+ Time left", { type: "src", key: "r_left" }],
        ["+ Round number", { type: "src", key: "r_round" }], ["+ Last stretch", { type: "src", key: "r_last" }]]],
      ["Logic", COLOR.cond, "", [
        ["+ is / is not", { type: "cond", op: "is" }], ["+ compare", { type: "cmp", op: "≥", n: 1 }],
        ["+ and", { type: "and" }], ["+ or", { type: "or" }], ["+ not", { type: "not" }]]],
      ["Screen actions · no score effect", COLOR.act, "", [
        ["+ Show", { type: "act", do: "show" }], ["+ Hide", { type: "act", do: "hide" }], ["+ Enable", { type: "act", do: "enable" }],
        ["+ Disable", { type: "act", do: "disable" }], ["+ Switch group", { type: "act", do: "switch", scope: "tile" }],
        ["+ Advance", { type: "act", do: "advance" }], ["+ Go back", { type: "act", do: "back" }]]],
      ["Score actions · changes scores", COLOR.score, "score", [
        ["+ Set to N", { type: "act", do: "set", n: 3 }], ["+ Add N", { type: "act", do: "add", n: 1 }],
        ["+ Raise to at least N", { type: "act", do: "raise", n: 3 }]]],
    ];
  }

  D.Flow = {
    OVER: OVER, UNTIL: UNTIL, SCOPE: SCOPE, ACTS: ACTS, IN: IN, OUT: OUT, PORT_LABEL: PORT_LABEL, OUT_LABEL: OUT_LABEL, REPEAT_WORDS: REPEAT_WORDS,
    isScore: isScore, rootSlot: rootSlot, placedGroups: placedGroups, sources: sources, flowOf: flowOf, ensureFlow: ensureFlow, node: node, ins: ins, block: block, group: group, groupOf: groupOf,
    flowKeys: flowKeys, flowName: flowName, upLoop: upLoop, repeatOf: repeatOf, perOf: perOf, srcLabel: srcLabel, condOptions: condOptions,
    valLabel: valLabel, ruleTarget: ruleTarget, tgtName: tgtName, actText: actText, exprText: exprText, nodeTitle: nodeTitle, kindText: kindText,
    colorOf: colorOf, ruleSentences: ruleSentences, whenInfo: whenInfo, canLink: canLink, whyNot: whyNot, answerBlocks: answerBlocks,
    scoreBlocks: scoreBlocks, scopesFor: scopesFor, lockedSet: lockedSet, fixNode: fixNode, fixConds: fixConds, addNode: addNode, connect: connect, disconnect: disconnect,
    removeNode: removeNode, sharedWith: sharedWith, sharedText: sharedText, scoreActsLost: scoreActsLost, removeBlockRefs: removeBlockRefs, removeGroupRefs: removeGroupRefs, usesOfBlock: usesOfBlock,
    usesOfGroup: usesOfGroup, palette: palette, esc: esc,
  };
})();
