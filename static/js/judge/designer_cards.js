/* The judge screen designer: the Not placed and Checks cards under the tabs. Both read what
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
            + '<button type="button" class="btn btn-sm btn-outline-secondary" data-sel="np:' + esc(i.id) + '">Add a block…</button></div>';
        }).join("")
        : '<p class="jd-hint">Every input of the rules is on a page.</p>')
      + "</div>", inputs.length > 0);
  }

  function checks(S) {
    var list = S.data.checks.slice();
    if (S.problem) list.unshift({ level: "must", text: S.problem, sel: null });
    var counts = { must: 0, todo: 0, note: 0 };
    list.forEach(function (c) { counts[c.level] += 1; });
    var pills = (S.mode === "library" ? ["must"] : ["must", "todo", "note"]).map(function (l) { return '<span class="pill ' + PILL[l][0] + '">' + counts[l] + " " + PILL[l][1] + "</span>"; }).join("");
    var rows = list.map(function (c) {
      var pill = '<span class="pill ' + PILL[c.level][0] + '">' + PILL[c.level][1] + "</span>";
      return c.sel
        ? '<button type="button" class="jd-check' + (isSel(S.sel, c.sel) ? " is-selected" : "") + '" data-sel="' + esc(c.sel) + '">' + pill + "<span>" + esc(c.text) + "</span></button>"
        : '<div class="jd-check">' + pill + "<span>" + esc(c.text) + "</span></div>";
    }).join("");
    return card("checks", "Checks " + (counts.must + counts.todo ? '<span class="muted">· ' + (counts.must + counts.todo) + "</span>" : ""), '<div class="panel-body"><div class="jd-pills" role="status">' + pills + "</div>"
      + (rows || '<p class="jd-hint">Nothing to fix.</p>') + "</div>", counts.must + counts.todo > 0);
  }

  // The cards sit under the inspector, in the left column of the tab on show (the one with a `[data-jd-cards]` slot:
  // Screen, Blocks), and at the foot of the page on a tab without a slot (Flow). A tab is shown or hidden by its
  // `hidden` attribute, so watching that moves the cards without the shell's help.
  function dock() {
    var cards = document.getElementById("jd-cards"), home = document.querySelector("[data-jd]");
    var to = document.querySelector(".jd-panel:not([hidden]) [data-jd-cards]") || home;
    if (cards && to && cards.parentNode !== to) to.appendChild(cards);
  }
  if (document.querySelector("[data-jd]")) new MutationObserver(dock).observe(document.querySelector("[data-jd]"), { attributes: true, attributeFilter: ["hidden"], subtree: true });

  D.Cards = {
    html: function (S) { return (S.mode === "library" ? "" : notPlaced(S)) + checks(S); }, // a template links nothing: no inputs to place
    remember: function (key, open) { chosen[key] = open; },
    dock: dock,
  };
})();
