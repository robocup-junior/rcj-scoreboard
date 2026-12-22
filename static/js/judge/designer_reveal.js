/* The judge screen designer: where a click on a Check lands. `D.Reveal.show(target, field)` finds what the Check names
 * once the tab that draws it has painted (the Flow tab loads its editor on first use, so it may take a moment), scrolls
 * it into view, flashes it (an outline that fades; a steady one when the visitor prefers reduced motion) and puts the focus on
 * the field the Check is about. The shell has already selected the target and opened its tab (designer.js `jump`).
 *   target: {t, id}  t = blk | grp | chip (a row of the Blocks tab), np (the new-block form), node (a node of the Flow
 *                    tab), flow (the Flow tab's flow bar), tile | pal (a tile or a palette chip of the Screen tab:
 *                    the id may end in `@<device>/<page>`, the grid has switched to it).
 *   field: "label", "link", "hidden", "members": which input of the open row to focus (FIELD). */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var WAIT = 3000, SETTLE = 1200, FLASH = 1800, token = 0; // FLASH: as long as the animation of .jd-flash (rescue-designer.css)
  var FIELD = {
    blk: { label: "#bk-label", link: "#bk-link", hidden: "#bk-hidden" },
    grp: { label: "#bk-g-label", members: "#bk-g-add" },
    chip: { link: "#bk-chip-link" },
  };

  function quoted(text) { return '"' + CSS.escape(text) + '"'; }
  function ref(id) { return id.replace(/@.*$/, ""); }

  function find(t) {
    var id = ref(t.id);
    switch (t.t) {
      case "blk": case "grp": case "chip": return document.querySelector('[data-row=' + quoted(t.t + ":" + id) + ']');
      case "np": return document.querySelector('[data-row="new-block"]');
      case "node": return document.getElementById("rg-node-" + id.slice(id.indexOf(":") + 1));
      case "flow": return document.querySelector('#jd-panel-flow .fw-sub-bar [aria-pressed="true"]');
      case "tile": return document.querySelector('#jd-preview .jd-ot[data-ref=' + quoted(id) + ']');
      case "pal": return document.querySelector('#jd-panel-screen [data-pal=' + quoted(id) + ']');
    }
    return null;
  }

  function visible(el) { return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length); }

  function flash(el) {
    el.classList.remove("jd-flash");
    void el.offsetWidth; // the same animation again when the same Check is clicked twice
    el.classList.add("jd-flash");
    clearTimeout(el.__flash);
    el.__flash = setTimeout(function () { el.classList.remove("jd-flash"); }, FLASH);
  }

  function land(el, t, field) {
    var input = t.t === "np" ? el.querySelector("input[data-f]") : field && FIELD[t.t] && el.querySelector(FIELD[t.t][field]);
    if (t.t === "node" && window.RuleGraph && window.RuleGraph.view) window.RuleGraph.view.reveal(el, true); // pans the canvas and the page to it
    else el.scrollIntoView({ block: "center", inline: "nearest" });
    flash(el);
    if (input) input.focus({ preventScroll: true });
    else if (t.t === "tile" || t.t === "pal") el.focus({ preventScroll: true });
  }

  // The Flow tab's editor draws a node again (a new element, or the class of the old one set anew) when the server's answer
  // about the flow arrives, which drops the flash: for a moment after landing, the target gets it back.
  function settle(el, t, mine, end) {
    var now;
    if (mine !== token || performance.now() > end) return;
    now = find(t);
    if (now && visible(now) && !now.classList.contains("jd-flash")) { flash(now); el = now; }
    requestAnimationFrame(function () { settle(el, t, mine, end); });
  }

  function show(t, field) {
    var mine = ++token, end = performance.now() + WAIT;
    (function tick() {
      var el;
      if (mine !== token) return; // another Check was clicked
      el = find(t);
      if (el && visible(el)) { land(el, t, field); settle(el, t, mine, performance.now() + SETTLE); }
      else if (performance.now() < end) requestAnimationFrame(tick);
    })();
  }

  D.Reveal = { show: show };
})();
