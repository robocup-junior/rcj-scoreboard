/* The judge screen designer, Flow tab: the inspector (right column) as HTML. `c = {api, doc, data}`;
 * `key` is the flow on show, `id` the selected node or null. The events are bound in designer_flow.js.
 * What a flow says is shown as sentences, the same words the Blocks tab uses for a group's rules. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var F = D.Flow, U = D.BlocksUI;
  var esc = U.esc, option = U.option, pill = U.pill;

  var LEVEL = { must: ["danger", "Must fix"], todo: ["warn", "To do"], note: ["mute", "Note"] };

  function select(n, k, label, items, cur) {
    var id = esc("fw-" + k + "-" + n.id);
    return '<div class="jd-field"><label class="form-label" for="' + id + '">' + esc(label) + '</label><select class="form-select" id="' + id + '" data-f="nf-' + k + '" data-id="' + esc(n.id) + '">'
      + items.map(function (o) {
        return o.group
          ? U.group(o.group, o.items.map(function (x) { return option(x[0], x[1], String(cur) === String(x[0])); }))
          : option(o[0], o[1], String(cur) === String(o[0]));
      }).join("") + "</select></div>";
  }

  function number(n, k, label, min) {
    var id = esc("fw-" + k + "-" + n.id);
    return '<div class="jd-field"><label class="form-label" for="' + id + '">' + esc(label) + '</label><input class="form-control" id="' + id + '" type="number" step="1"' + (min != null ? ' min="' + esc(min) + '"' : "")
      + ' data-f="nf-' + k + '" data-id="' + esc(n.id) + '" value="' + esc(n.n) + '"></div>';
  }

  function sourceItems(c) {
    var by = [], src = F.sources(c.data);
    Object.keys(src).forEach(function (k) {
      var g = by.filter(function (x) { return x.group === src[k].cat; })[0];
      if (!g) by.push(g = { group: src[k].cat, items: [] });
      g.items.push([k, src[k].label]);
    });
    return by;
  }

  function blockItems(c, key) {
    var mine = key === "run" ? null : F.group(c.doc, key), bs = F.answerBlocks(c.doc);
    function lab(b) { var g = F.groupOf(c.doc, b.id); return g ? g.label + " › " + b.label : b.label; }
    if (!mine) return bs.map(function (b) { return [b.id, lab(b)]; });
    return [
      { group: "This group", items: bs.filter(function (b) { return mine.members.indexOf(b.id) >= 0; }).map(function (b) { return [b.id, b.label]; }) },
      { group: "Another group", items: bs.filter(function (b) { return mine.members.indexOf(b.id) < 0; }).map(function (b) { return [b.id, lab(b)]; }) },
    ].filter(function (g) { return g.items.length; });
  }

  function targetItems(c, n) {
    var blocks = c.doc.blocks.filter(function (b) { return b.kind !== "text"; }).map(function (b) { return ["b:" + b.id, b.label]; });
    var groups = c.doc.groups.map(function (g) { return ["g:" + g.id, "Group " + g.label]; });
    if (n.do === "show" || n.do === "hide") return [{ group: "Groups", items: groups }, { group: "Blocks", items: blocks }];
    if (n.do === "enable" || n.do === "disable") return blocks;
    if (n.do === "switch") return groups;
    return [
      { group: "Counter blocks", items: F.scoreBlocks(c.doc).map(function (b) { return ["b:" + b.id, b.label]; }) },
      { group: "Rule inputs", items: (c.data.rule_targets || []).map(function (t) { return ["i:" + t.input + (t.field ? "." + t.field : ""), t.label]; }) },
    ];
  }

  function actionItems() {
    function of(kind) { return Object.keys(F.ACTS).filter(function (k) { return F.ACTS[k][0] === kind; }).map(function (k) { return [k, F.ACTS[k][1]]; }); }
    return [{ group: "Screen actions", items: of("Screen") }, { group: "Score actions", items: of("Score") }];
  }

  function raiseHint(n) {
    var N = Number(n.n) || 0;
    if (N <= 0) return "Value = the larger of what the judge entered and 0: nothing changes.";
    return "Value = the larger of what the judge entered and " + N + ": " + (N + 1) + " stays " + (N + 1) + (N > 1 ? ", " + Math.max(0, N - 2) + " becomes " + N : ", 0 becomes " + N) + ".";
  }

  function problemsOf(checks, key, id) {
    return checks.filter(function (k) { return k.sel === "node:" + key + ":" + id; });
  }

  function checkRows(list, empty) {
    return list.map(function (k) {
      var p = '<span class="pill ' + LEVEL[k.level][0] + '">' + LEVEL[k.level][1] + "</span>";
      return k.sel ? '<button type="button" class="jd-check" data-chk="' + esc(k.sel) + '">' + p + "<span>" + esc(k.text) + "</span></button>"
        : '<div class="jd-check">' + p + "<span>" + esc(k.text) + "</span></div>";
    }).join("") || '<p class="jd-hint">' + esc(empty) + "</p>";
  }

  // The checks of one flow: server checks whose `sel` names a node of it.
  function flowChecks(c, key) {
    return (c.data.checks || []).filter(function (k) { return (k.sel || "").indexOf("node:" + key + ":") === 0; });
  }

  function mapCard(c) {
    var i = c.data.facts_info, t;
    if (c.api.library()) return '<p class="jd-hint">A template has no map: the flow reads the map of the stage that copies it.</p>';
    if (!i) return "";
    t = i.stretches ? "The stage's map has " + i.stretches + " stretch" + (i.stretches === 1 ? "" : "es") + "." : i.tiles ? "The stage's map has tiles the judge picks." : i.kind ? "The stage's map has no stretches or picked tiles to loop over." : "The stage has no map yet.";
    return "<h4>The stage's map</h4><div class=\"jd-ro\">" + esc(t) + '</div><p class="jd-hint">The flow reads the map; nothing is set per league.</p>';
  }

  function flowHtml(c, key) {
    var run = key === "run", rules = run ? [] : F.ruleSentences(c, key), g = !run && F.group(c.doc, key), when = !run && F.whenInfo(c, key);
    return '<h3 class="jd-h">' + esc(F.flowName(c.doc, key)) + "</h3>"
      + '<p class="jd-hint">' + (run
        ? "The Run flow decides which groups the judge sees. A loop goes through what the map knows (stretches, tiles); a step shows a group, and a branch can show another group when a map fact holds."
        : "A group's flow reacts to the judge's answers, the map and the run. <b>Source → logic → action.</b> Screen actions change only what is shown; score actions change a value and re-score runs.") + "</p>"
      + '<div class="jd-ro"><b>Screen actions</b> show, hide, enable, disable, switch group, advance, go back. No score effect.</div>'
      + '<div class="jd-ro"><b>Score actions</b> set, add, raise to at least N. They carry “Changes scores” and open the re-score dialog on save.</div>'
      + (run ? mapCard(c) : "")
      + (g ? '<h4>How it is shown</h4><div class="jd-ro">' + esc(F.REPEAT_WORDS[F.repeatOf(c.doc, key)]) + (when.cond ? " · when " + esc(when.text) : "") + (when.never ? "" : "") + '</div>'
        + (when.node ? '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="goto-node" data-key="run" data-id="' + esc(when.node) + '">Select it in the Run flow</button>' : "") : "")
      + (g ? "<h4>Rules</h4>" + (rules.map(function (r) {
        return '<button type="button" class="jd-check" data-act="goto-node" data-key="' + esc(key) + '" data-id="' + esc(r.id) + '"><span>' + esc(r.text) + (r.score ? " " + pill("Changes scores", "warn") : "") + "</span></button>";
      }).join("") || '<p class="jd-hint">No rules yet. Add nodes from the palette.</p>') : "")
      + "<h4>Checks for this flow</h4>" + checkRows(flowChecks(c, key), "No problems found.");
  }

  function nodeHtml(c, key, n) {
    var f = F.flowOf(c.doc, key), score = n.type === "act" && F.isScore(n.do), lockScore = c.api.library() && !!F.lockedSet(f)[n.id], out = "", problems = problemsOf(c.data.checks || [], key, n.id);
    var pills = pill(n.type === "act" ? (score ? "Score action" : "Screen action") : n.type === "src" ? "Source" : n.type === "loop" ? "Loop" : "Logic")
      + (score ? pill("Changes scores", "warn") : n.type === "act" ? pill("No score effect") : "")
      + problems.map(function (k) { return '<span class="pill ' + LEVEL[k.level][0] + '">' + LEVEL[k.level][1] + "</span>"; }).join("");
    out += '<h3 class="jd-h">' + esc(F.nodeTitle(c, f, n, key)) + '</h3><div class="jd-pills">' + pills + "</div>";
    out += problems.map(function (k) { return U.problem(k.text); }).join("");
    if (score && F.sharedText(c.data)) out += '<p class="jd-hint jd-shared">' + esc(F.sharedText(c.data)) + "</p>";
    if (lockScore) out += '<p class="jd-hint">' + (score ? "Score actions" : "What decides a score action") + " belong to the rule set: edit them on a stage. This one is kept with the template.</p>";
    out += '<fieldset class="jd-fields"' + (lockScore ? " disabled" : "") + ">";
    if (n.type === "loop") {
      out += select(n, "over", "Loop over", Object.keys(F.OVER).map(function (k) { return [k, F.OVER[k].replace(/^For each /, "").replace(/^Once for/, "once for")]; }), n.over)
        + select(n, "until", "Until", Object.keys(F.UNTIL).map(function (k) { return [k, F.UNTIL[k]]; }), n.until);
      if (c.data.facts_info && c.data.facts_info.stretches) out += '<p class="jd-hint">The stage\'s map has ' + c.data.facts_info.stretches + " stretches.</p>";
    } else if (n.type === "src") {
      out += select(n, "key", "Source", sourceItems(c), n.key);
      out += n.key === "answer" ? select(n, "block", "Block", blockItems(c, key), n.block) : '<p class="jd-hint">' + (/^m_/.test(n.key) ? "Read from the stage's map." : "Read from the running run.") + "</p>";
    } else if (n.type === "cond") {
      out += select(n, "op", "Operator", [["is", "is"], ["isnot", "is not"]], n.op) + select(n, "val", "Value", F.condOptions(c, f, n), n.val);
    } else if (n.type === "cmp") {
      out += select(n, "op", "Operator", ["<", "≤", "=", "≥", ">"].map(function (x) { return [x, x]; }), n.op) + number(n, "n", "Number");
    } else if (n.type === "and" || n.type === "or" || n.type === "not") {
      out += '<p class="jd-hint">' + (n.type === "and" ? "True when every connected input is true." : n.type === "or" ? "True when any connected input is true." : "Flips its input.") + "</p>";
    } else if (n.type === "act") {
      out += select(n, "do", "Action", actionItems(), n.do);
      if (n.do !== "advance" && n.do !== "back") out += select(n, "tgt", n.do === "switch" ? "Switch to group" : "Target", targetItems(c, n), n.tgt);
      if (n.do === "switch") out += select(n, "scope", "Applies to", [["tile", "the selected tile"], ["run", "the whole run"]], n.scope);
      if (score) {
        out += select(n, "scope", "Applies to", F.scopesFor(c, n.tgt).map(function (k) { return [k, F.SCOPE[k]]; }), n.scope) + number(n, "n", "Number", 0)
          + '<p class="jd-hint">' + ({ set: "Value = N, whatever was entered; the stepper is locked.", add: "Value = what the judge entered plus N.", raise: raiseHint(n) })[n.do] + "</p>";
      } else {
        out += '<p class="jd-hint">' + ({ show: "Makes the group or block visible.", hide: "Hides it.", enable: "Lets the judge use the block.", disable: "Greys the block out.", switch: "Draws another group's blocks in this group's tile.", advance: "Closes the stretch and opens the next one.", back: "Goes back to the stretch before." })[n.do] + " No score effect.</p>";
      }
    }
    out += "</fieldset>";
    out += connectField(c, key, f, n) + linkList(c, key, f, n)
      + '<div class="jd-actions">' + (lockScore ? "" : '<button type="button" class="btn btn-sm btn-outline-danger" data-act="del-node" data-id="' + esc(n.id) + '">Delete node</button>') + "</div>";
    var bid = n.type === "src" && n.key === "answer" ? n.block : n.type === "act" && (n.tgt || "").charAt(0) === "b" ? n.tgt.slice(2) : null;
    if (bid && F.block(c.doc, bid)) out += '<p class="jd-hint">The block this node ' + (n.type === "src" ? "reads" : "changes") + ': <button type="button" class="btn btn-link btn-sm p-0" data-act="open-block" data-id="' + esc(bid) + '">' + esc(F.block(c.doc, bid).label) + " →</button></p>";
    return out;
  }

  // The keyboard (and touch) way to wire: choose where this node's output goes.
  function connectField(c, key, f, n) {
    var targets;
    if (!F.OUT[n.type]) return "";
    targets = f.nodes.filter(function (t) {
      return t !== n && F.canLink(c, n, t) && !f.links.some(function (l) { return l.from === n.id && l.to === t.id; }) && !(c.api.library() && F.lockedSet(f)[t.id]);
    });
    return '<div class="jd-field"><label class="form-label" for="fw-connect">Connect to</label><select class="form-select" id="fw-connect" data-f="connect" data-id="' + esc(n.id) + '">'
      + option("", targets.length ? "Choose a node…" : "No node to connect to", true, true)
      + targets.map(function (t) { return option(t.id, F.nodeTitle(c, f, t, key), false); }).join("") + "</select></div>";
  }

  function linkList(c, key, f, n) {
    var mine = f.links.filter(function (l) { return l.from === n.id || l.to === n.id; }), lockedIds = c.api.library() ? F.lockedSet(f) : {};
    if (!mine.length) return "";
    return "<h4>Links</h4>" + mine.map(function (l) {
      var a = F.node(f, l.from), b = F.node(f, l.to);
      if (!a || !b) return "";
      return '<div class="bk-member"><span>' + esc(F.nodeTitle(c, f, a, key)) + " → " + esc(F.nodeTitle(c, f, b, key)) + '</span>' + (lockedIds[l.to] ? "" : '<button type="button" class="btn btn-sm btn-outline-secondary" data-act="unlink" data-from="' + esc(l.from) + '" data-to="' + esc(l.to) + '" aria-label="Delete the link ' + esc(F.nodeTitle(c, f, a, key)) + " to " + esc(F.nodeTitle(c, f, b, key)) + '">✕</button>') + "</div>";
    }).join("");
  }

  D.FlowInspector = {
    html: function (c, key, id) {
      var n = id && F.node(F.flowOf(c.doc, key), id);
      return n ? nodeHtml(c, key, n) : flowHtml(c, key);
    },
    flowChecks: flowChecks, checkRows: checkRows,
  };
})();
