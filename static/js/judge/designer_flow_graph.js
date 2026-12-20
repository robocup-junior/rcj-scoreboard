/* The judge screen designer, Flow tab: a flow (`doc.flows[key]`, designer_flow_model.js) as the rule graph
 * editor's graph (window.RuleGraph) and back. No DOM, no RuleGraph calls: the tab (designer_flow.js) does those.
 *
 * A flow node `{id, type, x, y, ...}` is the graph node `{id, type: <palette type>, label: <its title>,
 * pos: {x, y}, settings: <the rest of the flow node, with its type>}`; a flow link `{from, to}` is
 * `{id, type: <kind the output gives>, from: {node, port: "out"}, to: {node, port: "in"}}`. The palette types
 * are the server's (rescue/judge/flow_graph.py): `loop`, `src_<key>`, `cond`, `cmp`, `and`, `or`, `not`,
 * `act_<action>`.
 *   toGraph(c, key, prev, seen)  the graph of flow `key`; link ids and the positions the editor moved on its own are kept
 *   sig(graph)                   what makes two graphs the same flow (not the link ids); `toGraph` keeps a position the editor chose itself, so a position here is the flow's or that
 *   diff(c, key, graph, lib)     what the editor changed against the flow: {added, removed, moved, changed (a node's settings, from its pop-up), linksAdded, linksRemoved}
 *   apply(c, key, d)             make the flow what the editor drew (inside api.commit) */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var F = D.Flow;

  function rgType(n) {
    if (n.type === "src") return n.key === "answer" ? "src_answer" : "src_" + n.key;
    return n.type === "act" ? "act_" + n.do : n.type;
  }

  function settings(n) {
    var s = JSON.parse(JSON.stringify(n));
    delete s.id; delete s.x; delete s.y;
    return s;
  }

  // The settings as text with sorted keys: two nodes with the same settings read the same.
  function same(a, b) {
    function text(o) { return JSON.stringify(Object.keys(o).sort().map(function (k) { return [k, o[k]]; })); }
    return text(a) === text(b);
  }

  function pos(n) { return { x: Math.round(Number(n.x)) || 0, y: Math.round(Number(n.y)) || 0 }; }
  function at(n) { return n.x + "," + n.y; }

  // `seen` ({node id: "x,y"}) is what the flow held when the graph was last drawn: a node the editor moved on its own
  // (it pushes overlapping nodes apart) keeps its place until the flow itself moves.
  function toGraph(c, key, prev, seen) {
    var f = F.flowOf(c.doc, key), old = {}, oldPos = {}, ids = {}, nodes, links;
    ((prev && prev.nodes) || []).forEach(function (n) { oldPos[n.id] = n.pos; });
    ((prev && prev.links) || []).forEach(function (l) { ids[l.from.node + ">" + l.to.node] = l.id; });
    nodes = f.nodes.map(function (n) {
      var p = pos(n), held = oldPos[n.id] && seen[n.id] === at(p);
      old[n.id] = n;
      seen[n.id] = at(p);
      return { id: n.id, type: rgType(n), label: F.nodeTitle(c, f, n, key), pos: held ? oldPos[n.id] : p, settings: settings(n) };
    });
    links = f.links.filter(function (l) { return old[l.from] && old[l.to]; }).map(function (l) {
      return { id: ids[l.from + ">" + l.to] || window.RuleGraph.newId("l"), type: F.OUT[old[l.from].type], from: { node: l.from, port: "out" }, to: { node: l.to, port: "in" } };
    });
    return { version: 1, nodes: nodes, links: links };
  }

  function sig(graph) {
    var nodes = graph.nodes.map(function (n) { return [n.id, n.type, n.label, n.pos.x, n.pos.y, n.settings]; }).sort(function (a, b) { return a[0] < b[0] ? -1 : 1; });
    var links = graph.links.map(function (l) { return l.from.node + ">" + l.to.node; }).sort();
    return JSON.stringify([nodes, links]);
  }

  function diff(c, key, graph, lib) {
    var f = F.flowOf(c.doc, key), have = {}, drawn = {}, lockedIds = lib ? F.lockedSet(f) : {}, d = { added: [], removed: [], moved: [], changed: [], linksAdded: [], linksRemoved: [] };
    f.nodes.forEach(function (n) { have[n.id] = n; });
    graph.nodes.forEach(function (n) {
      drawn[n.id] = n;
      var x = have[n.id];
      if (!x) { if (!(lib && F.isScore(n.settings.do))) d.added.push(n); }
      else {
        if (pos(x).x !== n.pos.x || pos(x).y !== n.pos.y) d.moved.push(n);
        if (!lockedIds[n.id] && !same(settings(x), n.settings)) d.changed.push(n);
      }
    });
    f.nodes.forEach(function (n) { if (!drawn[n.id] && !lockedIds[n.id]) d.removed.push(n.id); });
    graph.links.forEach(function (l) {
      var a = l.from.node, b = l.to.node;
      if (!f.links.some(function (x) { return x.from === a && x.to === b; }) && drawn[a] && drawn[b] && !lockedIds[b]) d.linksAdded.push([a, b]);
    });
    f.links.forEach(function (l) {
      if (!graph.links.some(function (x) { return x.from.node === l.from && x.to.node === l.to; }) && drawn[l.from] && drawn[l.to] && !lockedIds[l.to]) d.linksRemoved.push([l.from, l.to]);
    });
    return d;
  }

  function apply(c, key, d) {
    var f = F.ensureFlow(c.doc, key);
    d.changed.forEach(function (n) {
      var x = F.node(f, n.id), keep = { id: x.id, x: x.x, y: x.y };
      Object.keys(x).forEach(function (k) { delete x[k]; });
      Object.assign(x, n.settings, keep);
      F.fixNode(c.doc, x, c.data);
    });
    if (d.changed.length) F.fixConds(c, f);
    d.linksRemoved.forEach(function (l) { F.disconnect(f, l[0], l[1]); });
    d.removed.forEach(function (id) { F.removeNode(f, id); });
    d.added.forEach(function (n) { F.addNode(c, key, Object.assign({}, n.settings), { id: n.id, x: n.pos.x, y: n.pos.y }); });
    d.linksAdded.forEach(function (l) { F.connect(c, key, l[0], l[1]); });
    d.moved.forEach(function (n) {
      var x = F.node(f, n.id);
      x.x = n.pos.x;
      x.y = n.pos.y;
    });
  }

  D.FlowGraph = { toGraph: toGraph, sig: sig, diff: diff, apply: apply };
})();
