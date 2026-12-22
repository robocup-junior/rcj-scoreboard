/* The judge screen designer: the Should fix the server cannot see, whether a page fits Try it's frame. Try it never shows a
 * scroll bar, so a page whose content is taller or wider than the window it is shown in is cut off. The renderer draws each
 * page on each device in a hidden frame (`Renderer.overflows`) and says; this module does that a moment after the draft
 * stops changing and gives the Checks card one To do per page that does not fit: a click goes to the tile at the bottom of
 * that arrangement on the Screen tab (selected and flashed like any Check's target), the one to make smaller or move up.
 * `D.Fit.checks(S)` returns the list for the draft now (the one before while the new one is measured);
 * `D.Fit.onChange(fn)` is told when a measurement ends with another list. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var WAIT = 400;
  var PAGES = { start: "Start", scoring: "Scoring", review: "Review and sign" };
  var DEVICES = { land: "Tablet landscape", port: "Tablet portrait", phone: "Phone" };
  var key = null, list = [], timer = null, listener = null, bundleSeen = null, bundleSeq = 0;

  function nameOf(S, ref) {
    var id = ref.slice(2), found;
    if (ref[0] === "f") found = S.data.bundle.tiles.fixed[id];
    else found = (ref[0] === "g" ? S.doc.groups : S.doc.blocks).filter(function (x) { return x.id === id; })[0];
    return (found && (found.name || found.label)) || ref;
  }

  // The tile whose bottom edge is lowest: what makes the page tall.
  function lowest(arr) {
    return arr.reduce(function (a, t) { return !a || t.y + t.h > a.y + a.h ? t : a; }, null);
  }

  function measure(S) {
    var R = window.RCJJudge.Renderer, bundle = Object.assign({}, S.data.bundle, { screen: JSON.parse(JSON.stringify(S.doc)) }), found = [];
    D.Layouts.PAGES.forEach(function (page) {
      var over = D.Layouts.DEVICES.filter(function (device) {
        try { return R.overflows(bundle, page, device); } catch (e) { return false; } // a page the renderer cannot draw is not this Check's to report
      });
      var first = over[0], own, arr, tile;
      if (!first) return;
      own = D.Layouts.arrangement(S.doc, page, first);
      arr = own || D.Layouts.arrangement(S.doc, page, "land"); // a device with no arrangement stacks the landscape one
      tile = arr && lowest(arr);
      found.push({
        level: "todo",
        text: "The " + PAGES[page] + " page does not fit Try it's frame on " + over.map(function (d) { return DEVICES[d]; }).join(", ")
          + ": the bottom of it is cut off." + (tile ? " Make “" + nameOf(S, tile.ref) + "” smaller or move it up." : ""),
        sel: tile ? "tile:" + tile.ref + "@" + (own ? first : "land") + "/" + page : null,
      });
    });
    return found;
  }

  function checks(S) {
    // another bundle (a rule or map change from the server: the map's rows, the stretches) is measured again too
    if (bundleSeen !== S.data.bundle) { bundleSeen = S.data.bundle; bundleSeq += 1; }
    var now = JSON.stringify([S.doc, S.map, bundleSeq]);
    if (now === key) return list;
    key = now;
    clearTimeout(timer);
    timer = setTimeout(function () {
      (document.fonts ? document.fonts.ready : Promise.resolve()).then(function () {
        var next;
        if (key !== now) return; // the draft changed again: its own timer measures
        next = measure(S);
        if (JSON.stringify(next) !== JSON.stringify(list)) { list = next; if (listener) listener(); }
      });
    }, WAIT);
    return list;
  }

  D.Fit = { checks: checks, onChange: function (fn) { listener = fn; } };
})();
