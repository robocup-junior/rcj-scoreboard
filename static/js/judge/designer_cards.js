/* The judge screen designer's Checks card, under the tabs. It reads what the server sent (`checks`; the To dos in it come
 * from the one function the Judge screen tile and the Rules page's strip use, so the lists are the same). Each row is a
 * button that jumps to the problem: it opens the tab, selects the region, scrolls it into view, flashes it and focuses the field
 * the Check is about (D.Reveal, designer.js `jump`). A Check with an `href` (an element type that feeds no rule input) is a link to
 * the page that answers it. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var esc = window.RCJJudge.util.esc, BU = D.BlocksUI;

  // A card the organizer opened or closed stays that way; until then it is open when it has work in it.
  var chosen = {};
  function card(key, title, body, openByDefault) {
    var open = key in chosen ? chosen[key] : openByDefault;
    return '<details class="panel jd-card" data-card="' + key + '"' + (open ? " open" : "") + '><summary class="panel-head"><span class="panel-title">' + title + "</span></summary>" + body + "</details>";
  }

  // `text` is a Check's target: "blk:b1#label" names the row of b1, "tile:f:rv_list@port" the tile (the device is not part of the selection).
  function isSel(sel, text) { return !!sel && sel.t + ":" + sel.id === text.replace(/[#@].*$/, ""); }

  function checks(S) {
    var list = S.data.checks.concat(D.Layouts.sizeChecks(S.doc, S.data.bundle.tiles), D.Fit.checks(S)); // the server's, and the ones the page measures (designer_fit.js)
    if (S.problem) list.unshift({ level: "must", text: S.problem, sel: null });
    var counts = { must: 0, todo: 0, note: 0 };
    list.forEach(function (c) { counts[c.level] += 1; });
    var pills = (S.mode === "library" ? ["must"] : ["must", "todo", "note"]).map(function (l) { return BU.pill(counts[l] + " " + BU.LEVEL[l][1], BU.LEVEL[l][0]); }).join("");
    var rows = list.map(function (c) {
      var pill = BU.levelPill(c.level);
      if (c.href) return '<a class="jd-check" href="' + esc(c.href) + '">' + pill + "<span>" + esc(c.text) + " Open the element type →</span></a>"; // answered on another page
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
    html: checks,
    remember: function (key, open) { chosen[key] = open; },
    dock: dock,
  };
})();
