/* The judge screen designer: the tile arrangements of the screen document and what can be done to them.
 * Pure functions on `doc.layouts[page][device]` (a list of {ref, x, y, w, h} in reference pixels of the tile area), no DOM.
 * The limits are the server's (rescue/judge/tiles.py, read from `bundle.tiles`); the server still
 * refuses an invalid arrangement, these functions never produce one: no overlap, inside the grid,
 * inside the limits of the tile's ref. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var SNAP = 8; // repeats tiles.SNAP (rescue/judge/tiles.py)
  var DEVICES = ["land", "port", "phone"];
  var PAGES = ["start", "scoring", "review"];

  function clamp(n, lo, hi) { return Math.max(lo, Math.min(n, hi)); }

  function overlap(a, b) {
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  }

  function find(arr, ref) { return arr.filter(function (t) { return t.ref === ref; })[0] || null; }

  function snap(n) { return Math.round(n / SNAP) * SNAP; }

  // The tile area {w, h} of a page on a device, in reference px (`grid` is `bundle.tiles.grid`).
  function area(grid, page, device) {
    return { w: grid.width[device], h: (page === "review" ? grid.review_height : grid.height)[device] };
  }

  // Does the rectangle `c` leave the tile area or sit on a tile other than `ignore`? `gap` keeps that much air around it.
  function blocked(arr, c, box, ignore, gap) {
    var g = gap || 0;
    if (c.x < 0 || c.y < 0 || c.w < 1 || c.h < 1 || c.x + c.w > box.w || c.y + c.h > box.h) return true;
    return arr.some(function (t) {
      return t.ref !== ignore && overlap({ x: t.x - g, y: t.y - g, w: t.w + 2 * g, h: t.h + 2 * g }, c);
    });
  }

  // The first spot (reading order, on the 8 px grid) for a w x h tile, from row `fromY` down.
  function scan(arr, w, h, box, fromY, gap) {
    for (var y = fromY || 0; y + h <= box.h; y += SNAP) {
      for (var x = 0; x + w <= box.w; x += SNAP) {
        if (!blocked(arr, { x: x, y: y, w: w, h: h }, box, null, gap)) return { x: x, y: y };
      }
    }
    return null;
  }

  // The arrangement of a page for a device; null when it has none (the judge then stacks the landscape one).
  function arrangement(doc, page, device) {
    var p = doc.layouts && doc.layouts[page];
    return (p && p[device]) || null;
  }

  // The groups without a tile of their own that a switch draws in group `slot`'s tile.
  function sharing(doc, slot) {
    var F = window.RCJJudge.Flow, placed = F.placedGroups({ screen: doc });
    return F.sharers({ screen: doc }, slot).filter(function (id) { return !placed.has(id); });
  }

  // The limits {min, max, def, least} of a tile's ref, as tiles.limits on the server computes them. A group's real
  // minimum height depends on its width (its blocks flow side by side when it is wide): `D.Layouts.measure(doc, id, w, device)`
  // (set by designer.js from the renderer) answers the px the tile needs at width `w` of `device` (default: landscape; the font of a phone is smaller);
  // `min[1]` is that height, `least` the smallest size {min width, height at it}.
  function limits(doc, info, ref, w, device) {
    var kind = ref.slice(0, 1), id = ref.slice(2), found, lim, wide = 0;
    if (kind === "f") return ref in MEASURED ? measuredFixed(doc, info, ref, w, device) : withLeast(info.fixed[id] || null);
    if (kind === "b") {
      found = doc.blocks.filter(function (b) { return b.id === id; })[0];
      return found ? withLeast(info.kinds[found.kind]) : null;
    }
    found = doc.groups.filter(function (g) { return g.id === id; })[0];
    if (!found) return null;
    // the tile also draws the groups a switch puts in its place: it is measured for the largest of them
    var ids = [id].concat(sharing(doc, id));
    doc.groups.forEach(function (g) {
      if (ids.indexOf(g.id) < 0) return;
      g.members.forEach(function (m) {
        var b = doc.blocks.filter(function (x) { return x.id === m; })[0];
        if (b) wide = Math.max(wide, info.kinds[b.kind].min[0]);
      });
    });
    wide = Math.max(wide, 248); // at least 3 columns wide, as the server does
    var most = function (o) { return Math.max.apply(null, Object.keys(o).map(function (k) { return o[k]; })); };
    var maxH = Math.min(Math.max(most(info.grid.height), most(info.grid.review_height)), 760);
    // content taller than a tile may be still gets a size the server takes (the judge's phone page grows with it)
    var high = function (at) {
      return Math.min(maxH, Math.max.apply(null, [56].concat(D.Layouts.measure ? ids.map(function (i) { return Math.ceil(D.Layouts.measure(doc, i, at, device) / SNAP) * SNAP; }) : [])));
    };
    var defW = Math.max(wide, 328);
    w = Math.max(w || defW, wide);
    lim = {
      min: [wide, high(w)],
      max: [most(info.grid.width), maxH],
      def: [defW, high(defW)],
      least: [wide, high(wide)],
    };
    return lim;
  }

  // The Run clock, Stretches and Map tiles draw their real content, so their least height is what it measures at the
  // tile's width and no less than the server's: they shrink to the content and no further. The Map tile is free in both
  // directions down to the server's floor (the map is fitted into it); only its default height follows the map's shape
  // at the default width. The clock's least width is the
  // width at which its ▶ still fits inside the tile (measured, rounded up to 8 px); its least height is exact. The other
  // two are snapped up to 8 px.
  var MEASURED = { "f:st_name": "snap", "f:st_team_photo": "snap", "f:st_robot_photo": "snap", "f:st_inspection": "snap", "f:sc_clock": "exact", "f:sc_stretches": "snap", "f:sc_map": "snap", "f:rv_map": "snap" };
  function measuredFixed(doc, info, ref, w, device) {
    var lim = info.fixed[ref.slice(2)], exact = MEASURED[ref] === "exact";
    if (!lim) return null;
    var least = exact && D.Layouts.measureMinWidth ? Math.max(lim.min[0], Math.ceil(D.Layouts.measureMinWidth(doc, ref, device) / SNAP) * SNAP) : lim.min[0];
    var high = function (at) {
      var h = D.Layouts.measure ? D.Layouts.measure(doc, ref, at, device) : 0;
      h = exact ? h : Math.ceil(h / SNAP) * SNAP;
      return Math.min(Math.max(lim.min[1], h), lim.max[1]);
    };
    w = Math.max(w || lim.def[0], least);
    var free = /^f:(sc|rv)_map$/.test(ref), low = function (at) { return free ? lim.min[1] : high(at); };
    return {
      min: [least, low(w)], max: lim.max, // `least` places a tile that found no room: the map's proportions still
      def: [Math.max(lim.def[0], least), free ? high(lim.def[0]) : Math.max(lim.def[1], high(lim.def[0]))],
      least: [least, high(least)],
    };
  }

  // The Must fix the page finds itself: a clock tile smaller than its content (the server cannot measure it, so it only
  // holds the loosest floor): [{level, text, sel}]. Any way a size got there (a template, a pasted layout) shows here.
  var CHECKED = ["f:sc_clock"];
  function sizeChecks(doc, info) {
    var out = [];
    eachArrangement(doc, function (arr, page, device) {
      arr.forEach(function (t) {
        var lim, name;
        if (CHECKED.indexOf(t.ref) < 0) return;
        lim = limits(doc, info, t.ref, t.w, device);
        if (!lim || (t.w >= lim.min[0] && t.h >= lim.min[1])) return;
        name = info.fixed[t.ref.slice(2)].name;
        out.push({
          level: "must",
          text: "The " + name + " tile on the " + PAGE_NAMES[page] + " page, " + DEVICE_NAMES[device] + " is " + t.w + " by " + t.h
            + " px; its content needs at least " + lim.min[0] + " by " + lim.min[1] + " px. Make the tile bigger.",
          sel: "tile:" + t.ref + "@" + device + "/" + page,
        });
      });
    });
    return out;
  }
  var PAGE_NAMES = { start: "Start", scoring: "Scoring", review: "Review and sign" };
  var DEVICE_NAMES = { land: "Tablet landscape", port: "Tablet portrait", phone: "Phone" };

  function withLeast(lim) { return lim && Object.assign({ least: lim.min }, lim); }

  // Every page and device arrangement that holds `ref` (not the fixed tiles' own page rule: a ref sits on one page).
  function eachArrangement(doc, fn) {
    PAGES.forEach(function (page) {
      DEVICES.forEach(function (device) {
        var arr = arrangement(doc, page, device);
        if (arr) fn(arr, page, device);
      });
    });
  }

  // `ref` is on no page and no device any more (a deleted block, a block that joined a group).
  function removeRef(doc, ref) {
    eachArrangement(doc, function (arr) {
      for (var i = arr.length - 1; i >= 0; i--) if (arr[i].ref === ref) arr.splice(i, 1);
    });
  }

  // The limits of `ref` changed (a group got another member): bring each of its tiles inside them, a group at
  // the height its own width needs. A tile that cannot grow where it sits goes from that arrangement (the Checks note it).
  function fitRef(doc, ref, info) {
    eachArrangement(doc, function (arr, page, device) {
      var t = find(arr, ref), box = area(info.grid, page, device), c, lim = t && limits(doc, info, ref, undefined, device);
      if (!t || !lim) return;
      c = { x: t.x, y: t.y, w: clamp(t.w, lim.min[0], Math.min(lim.max[0], box.w)) };
      lim = limits(doc, info, ref, c.w, device);
      c.h = clamp(t.h, lim.min[1], Math.min(lim.max[1], box.h));
      if (c.x + c.w > box.w) c.x = box.w - c.w;
      if (c.y + c.h > box.h) c.y = box.h - c.h;
      if (blocked(arr, c, box, ref)) {
        arr.splice(arr.indexOf(t), 1); // grow it where it stands, else in the first free spot, else it leaves
        var free = scan(arr, c.w, c.h, box);
        if (free) arr.push({ ref: ref, x: free.x, y: free.y, w: c.w, h: c.h });
      } else { t.x = c.x; t.y = c.y; t.w = c.w; t.h = c.h; }
    });
  }

  // Every group's tile inside its limits (a Run-flow edit can make a group's limits grow).
  function refitGroups(doc, info) {
    doc.groups.forEach(function (g) { fitRef(doc, "g:" + g.id, info); });
  }

  // Where a new tile goes in `arr`: each of `sizes` (default, then least) in the first free spot of the area.
  function place(arr, sizes, box, fromY, gap) {
    for (var j = 0, s; j < sizes.length; j++) {
      s = scan(arr, sizes[j][0], sizes[j][1], box, fromY, gap);
      if (s) return { x: s.x, y: s.y, w: sizes[j][0], h: sizes[j][1] };
    }
    return null;
  }

  function spot(arr, lim, box) { return place(arr, [lim.def, lim.least], box); }

  // The landscape arrangement packed into another device's tile area `box`. The tiles keep their reading order
  // (top to bottom, left to right), their limits and 8 px of air between them; on a phone (`full`) each gets the
  // full width. Fixed tiles are never left out: when reading order leaves no room for one, the fixed tiles go first.
  function reflow(src, box, limitsOf, full) {
    var order = src.slice().sort(function (a, b) { return a.y - b.y || a.x - b.x; });
    function pack(fixedFirst) {
      var out = [], left = [], cursor = 0, list = order;
      if (fixedFirst) {
        list = order.filter(function (t) { return t.ref[0] === "f"; }).concat(order.filter(function (t) { return t.ref[0] !== "f"; }));
      }
      list.forEach(function (t) {
        var lim = limitsOf(t.ref), w, h, s, from;
        if (!lim || lim.min[0] > box.w) { if (lim) left.push(t.ref); return; }
        w = clamp(full ? lim.max[0] : t.w, lim.min[0], Math.min(lim.max[0], box.w));
        h = clamp(t.h, limitsOf(t.ref, w).min[1], lim.max[1]);
        for (from = cursor; from >= 0 && !s; from = from > 0 ? 0 : -1) {
          s = place(out, [[w, h], lim.least], box, from, 8);
        }
        if (!s) { left.push(t.ref); return; }
        out.push({ ref: t.ref, x: s.x, y: s.y, w: s.w, h: s.h });
        if (!fixedFirst) cursor = s.y;
      });
      return { tiles: out, left: left };
    }
    var result = pack(false), lost = result.left.some(function (r) { return r[0] === "f"; });
    return lost ? pack(true) : result;
  }

  // The x and y positions of the edges a moving tile can line up with: the tile area's and every other tile's.
  function edges(arr, skip, box) {
    var xs = [0, box.w], ys = [0, box.h];
    arr.forEach(function (t) {
      if (skip.indexOf(t.ref) >= 0) return;
      xs.push(t.x, t.x + t.w);
      ys.push(t.y, t.y + t.h);
    });
    return { x: xs, y: ys };
  }

  // Pull the span [a, a + len] to the nearest of `list` within `tol` px: its start or end when moving, only its
  // end when resizing. Answers the new span and the edge it lined up with (null when none was near).
  function magnet(a, len, list, resize, tol) {
    var best = null;
    list.forEach(function (e) {
      var end = e - (a + len), start = e - a;
      if (Math.abs(end) <= tol && (!best || Math.abs(end) < Math.abs(best.d))) best = { d: end, e: e };
      if (!resize && Math.abs(start) <= tol && (!best || Math.abs(start) < Math.abs(best.d))) best = { d: start, e: e, start: true };
    });
    if (!best) return { a: a, len: len, guide: null };
    return resize ? { a: a, len: len + best.d, guide: best.e } : { a: a + best.d, len: len, guide: best.e };
  }

  D.Layouts = {
    measure: null, measureMinWidth: null, sizeChecks: sizeChecks,
    SNAP: SNAP, DEVICES: DEVICES, PAGES: PAGES, clamp: clamp, snap: snap, area: area, edges: edges, magnet: magnet,
    overlap: overlap, find: find, blocked: blocked, arrangement: arrangement,
    limits: limits, sharing: sharing, removeRef: removeRef, fitRef: fitRef, refitGroups: refitGroups, spot: spot, reflow: reflow,
  };
})();
