/* The judge screen designer, Conditions tab: the inspector (right column) as HTML for the selected
 * node or link of the graph. The events are bound in designer_conditions.js. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var U = D.BlocksUI, Gr = D.Graph, R = D.Rules;
  var esc = U.esc, pill = U.pill, option = U.option, field = U.field, problem = U.problem;
  var KIND = { src: "Block answer", cond: "Condition", act: "Action", tgt: "Target" };

  function help(ctx) {
    return '<h3 class="jd-h">Conditions</h3><p class="jd-hint">A condition turns the judge\'s answer into an effect. Read it left to right: <b>block answer → condition → action → target</b>.</p>'
      + '<p class="jd-hint"><b>Advance</b> goes on to the next round and scores nothing. <b>Raise to at least N</b>: the value is the larger of what was entered and N. <b>Set to N</b>: the value is N. <b>Add N</b>: what was entered plus N. They apply in this order: add, raise, set.</p>'
      + '<p class="jd-hint">Add nodes with the buttons above the graph, then drag from the round port on the right of a node to the port on the left of the next. A chain is saved with the judge screen once it is complete; until then it only lives on this page.</p>'
      + (ctx.data.shared > 1 ? '<p class="jd-hint">' + pill("Shared by " + ctx.data.shared + " stages", "mute") + " The rules of a question belong to the scoring rules; saving a change that affects scores asks you to re-score each stage.</p>" : "");
  }

  function targetOptions(ctx, n) {
    return option("", "Pick a target…", !n.target, true) + ctx.data.rule_targets.map(function (t) {
      var key = R.targetKey(t);
      return option(key, t.label + (t.round ? " · of this stretch" : ""), key === n.target);
    }).join("");
  }

  function sourceOptions(ctx, n) {
    var r = Gr.resolve(ctx, n), list = Gr.sources(ctx), out = option("", "Pick a block…", !r, true);
    out += list.map(function (b) { return option("b:" + b.id, b.label || "Untitled block", n.block === b.id); }).join("");
    if (r && !r.block) out += option("c:" + r.cid, r.label + " (not on this stage's screen)", true);
    if (r && r.block && list.indexOf(r.block) < 0) out += option("b:" + r.block.id, r.block.label, true);
    return out;
  }

  function connections(ctx, G, n) {
    var next = Gr.NEXT[n.type], out = "<h4>Connections</h4>", mine = G.links.filter(function (l) { return l.from === n.id || l.to === n.id; });
    out += mine.map(function (l) {
      var a = Gr.node(G, l.from), b = Gr.node(G, l.to), x = esc(Gr.title(ctx, G, a) + " → " + Gr.title(ctx, G, b));
      return '<div class="bk-member"><span>' + x + '</span><button type="button" class="btn btn-sm btn-outline-secondary" data-act="unlink" data-from="' + esc(l.from) + '" data-to="' + esc(l.to) + '" aria-label="Remove the link ' + x + '">✕</button></div>';
    }).join("") || '<p class="jd-hint">Not connected.</p>';
    if (next) {
      out += field("Connect to", "cg-connect", '<select class="form-select" id="cg-connect" data-f="n-connect" data-id="' + esc(n.id) + '"><option value="">Choose a ' + KIND[next].toLowerCase() + "…</option>"
        + G.nodes.filter(function (o) { return o.type === next && !G.links.some(function (l) { return l.from === n.id && l.to === o.id; }); }).map(function (o) { return option(o.id, Gr.title(ctx, G, o)); }).join("") + "</select>",
      "The keyboard way to draw a line.");
    }
    return out;
  }

  function nodeHtml(ctx, G, n) {
    var id = esc(n.id), c = n.type === "act" ? Gr.chains(ctx, G).filter(function (x) { return x.act.id === n.id; })[0] : null, r, t, b;
    var out = '<h3 class="jd-h">' + esc(Gr.title(ctx, G, n)) + '</h3><div class="jd-pills">' + pill(KIND[n.type]) + (n.type === "act" && n.op !== "advance" ? pill("Changes scores", "warn") : "") + "</div>";
    if (n.type === "src") {
      r = Gr.resolve(ctx, n);
      out += field("Block", "cg-block", '<select class="form-select" id="cg-block" data-f="n-block" data-id="' + id + '">' + sourceOptions(ctx, n) + "</select>",
        r && r.pending ? "This block asks nothing yet. It becomes a question with rules once a complete chain starts here." : "A Yes/No block. Its answer starts the chain.");
      if (r && r.bad) out += problem("That block is linked to an input, so it cannot start a rule.");
      if (r && r.cid) out += Gr.keptText(ctx, r.cid).map(function (t) { return '<p class="jd-hint">Kept as saved: ' + esc(t) + "</p>"; }).join("");
      if (r && r.block) out += '<p><button type="button" class="btn btn-sm btn-outline-secondary" data-act="open-block" data-id="' + esc(r.block.id) + '">Open the block →</button></p>';
    } else if (n.type === "cond") {
      out += field("The answer is", "cg-is", '<select class="form-select" id="cg-is" data-f="n-is" data-id="' + id + '">' + option("yes", "Yes", n.is) + option("no", "No", !n.is) + "</select>");
    } else if (n.type === "act") {
      out += field("Action", "cg-op", '<select class="form-select" id="cg-op" data-f="n-op" data-id="' + id + '">' + Gr.OPS.map(function (o) { return option(o[0], o[1], o[0] === n.op); }).join("") + "</select>");
      if (n.op !== "advance") {
        out += field("Number N", "cg-n", '<input class="form-control jd-num" id="cg-n" type="text" inputmode="numeric" data-f="n-n" data-id="' + id + '" value="' + esc(n.n) + '">',
          n.op === "at_least" ? "The value is the larger of what the judge entered and N." : n.op === "set" ? "The value is N, whatever was entered." : "The value is what was entered plus N.");
      } else {
        out += '<p class="jd-hint">Goes on to the next round. The judge can still go back.</p>';
      }
      if (c && c.problem) out += problem("Not saved yet: " + c.problem);
    } else {
      t = Gr.targetOf(ctx, n);
      out += field("Changes", "cg-target", '<select class="form-select" id="cg-target" data-f="n-target" data-id="' + id + '">' + targetOptions(ctx, n) + "</select>",
        t && t.round ? "Of this stretch: the rule is written for each list of stretches." : "");
      b = Gr.blockFor(ctx, t);
      if (b) out += '<p class="jd-hint">Shown to the judge as the block <b>' + esc(b.label) + "</b>.</p>";
    }
    return out + connections(ctx, G, n) + '<div class="jd-actions"><button type="button" class="btn btn-sm btn-outline-danger" data-act="del-node" data-id="' + id + '">Delete node</button></div>';
  }

  function linkHtml(ctx, G, key) {
    var i = key.indexOf(">"), a = Gr.node(G, key.slice(0, i)), b = Gr.node(G, key.slice(i + 1));
    return '<h3 class="jd-h">Link</h3><p>' + esc(Gr.title(ctx, G, a) + " → " + Gr.title(ctx, G, b)) + '</p><div class="jd-actions"><button type="button" class="btn btn-sm btn-outline-danger" data-act="unlink" data-from="' + esc(a.id) + '" data-to="' + esc(b.id) + '">Delete link</button></div>';
  }

  D.CondInspector = {
    KIND: KIND,
    html: function (ctx, G, sel, link) {
      var n = sel && sel.t === "node" && Gr.node(G, sel.id);
      if (n) return nodeHtml(ctx, G, n);
      if (link) {
        var i = link.indexOf(">");
        if (Gr.node(G, link.slice(0, i)) && Gr.node(G, link.slice(i + 1))) return linkHtml(ctx, G, link);
      }
      return help(ctx);
    },
  };
})();
