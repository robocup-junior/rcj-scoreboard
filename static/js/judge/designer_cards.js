/* The judge screen designer: the Not placed and Checks cards beside the preview. Both read what
 * the server sent (`todos`, `checks`: one function on the server, so these words and counts are
 * the tile's and the Rules page's). Each row is a button that selects the region. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var PILL = { must: ["danger", "Must fix"], todo: ["warn", "To do"], note: ["mute", "Note"] };

  var esc = window.RCJJudge.util.esc;

  // A card the organizer opened or closed stays that way; until then it is open when it has work in it.
  var chosen = {};
  function card(key, title, body, openByDefault) {
    var open = key in chosen ? chosen[key] : openByDefault;
    return '<details class="panel jd-card" data-card="' + key + '"' + (open ? " open" : "") + '><summary class="panel-head"><span class="panel-title">' + title + "</span></summary>" + body + "</details>";
  }

  function isSel(sel, text) { return !!sel && sel.t + ":" + sel.id === text; }

  function notPlaced(S) {
    var inputs = S.data.todos.inputs;
    return card("np", 'Not placed <span class="muted">· ' + inputs.length + "</span>", "<div class=\"panel-body\">"
      + (inputs.length
        ? inputs.map(function (i) {
          return '<div class="jd-np' + (isSel(S.sel, "np:" + i.id) ? " is-selected" : "") + '"><span><b>' + esc(i.label) + '</b><br><span class="jd-hint">' + esc(i.text) + '</span></span>'
            + '<button type="button" class="btn btn-sm" data-sel="np:' + esc(i.id) + '">Add to…</button></div>';
        }).join("")
        : '<p class="jd-hint">Every input of the rules is on a page.</p>')
      + "</div>", inputs.length > 0);
  }

  function checks(S) {
    var list = S.data.checks.slice();
    if (S.problem) list.unshift({ level: "must", text: S.problem, sel: null });
    var counts = { must: 0, todo: 0, note: 0 };
    list.forEach(function (c) { counts[c.level] += 1; });
    var pills = ["must", "todo", "note"].map(function (l) { return '<span class="pill ' + PILL[l][0] + '">' + counts[l] + " " + PILL[l][1] + "</span>"; }).join("");
    var rows = list.map(function (c) {
      var pill = '<span class="pill ' + PILL[c.level][0] + '">' + PILL[c.level][1] + "</span>";
      return c.sel
        ? '<button type="button" class="jd-check' + (isSel(S.sel, c.sel) ? " is-selected" : "") + '" data-sel="' + esc(c.sel) + '">' + pill + "<span>" + esc(c.text) + "</span></button>"
        : '<div class="jd-check">' + pill + "<span>" + esc(c.text) + "</span></div>";
    }).join("");
    return card("checks", "Checks " + (counts.must + counts.todo ? '<span class="muted">· ' + (counts.must + counts.todo) + "</span>" : ""), '<div class="panel-body"><div class="jd-pills" role="status">' + pills + "</div>"
      + (rows || '<p class="jd-hint">Nothing to fix.</p>') + "</div>", counts.must + counts.todo > 0);
  }

  // What an empty screen needs: somewhere to put elements, and a chip for each element type of the map.
  function build(S) {
    if (S.data.readonly) return "";
    var chips = D.Model.chipless().map(function (c) {
      return '<button type="button" class="btn btn-sm" data-act="chip-add" data-k="' + esc(c.key) + '">Add a chip for ' + esc(c.label) + "</button>";
    }).join("");
    var pages = (S.layout && S.layout.pages) || {};
    var bare = !Object.keys(pages).some(function (k) { return ((pages[k] || {}).sections || []).length; });
    return card("add", "Add", '<div class="panel-body jd-actions">'
      + '<button type="button" class="btn btn-sm" data-act="sec-add" data-p="start">Add a section to Start</button>'
      + '<button type="button" class="btn btn-sm" data-act="sec-add" data-p="scoring">Add a section to Scoring</button>'
      + chips + "</div>", bare);
  }

  D.Cards = {
    html: function (S) { return notPlaced(S) + checks(S) + build(S); },
    remember: function (key, open) { chosen[key] = open; },
  };
})();
