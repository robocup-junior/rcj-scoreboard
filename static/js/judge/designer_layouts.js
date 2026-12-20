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
  // `safe` (not on the Review page): how far down new tiles are put, so a tablet shows the screen big enough.
  function area(grid, page, device) {
    var review = page === "review";
    return { w: grid.width[device], h: (review ? grid.review_height : grid.height)[device], safe: review ? 0 : grid.safe_height[device] };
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

  // Within the safe height of the area first, then anywhere in it.
  function firstFree(arr, w, h, box, fromY, gap) {
    var safe = box.safe && box.safe < box.h ? scan(arr, w, h, { w: box.w, h: box.safe }, fromY, gap) : null;
    return safe || scan(arr, w, h, box, fromY, gap);
  }

  // The arrangement of a page for a device; null when it has none (the judge then stacks the landscape one).
  function arrangement(doc, page, device) {
    var p = doc.layouts && doc.layouts[page];
    return (p && p[device]) || null;
  }

  // The limits {min, max, def, least} of a tile's ref, as tiles.limits on the server computes them. A group's real
  // minimum height depends on its width (its blocks flow side by side when it is wide): `D.Layouts.measure(doc, id, w)`
  // (set by designer.js from the renderer) answers the px the tile needs at width `w` (default: its default width);
  // `min[1]` is that height, `least` the smallest size {min width, height at it}.
  function limits(doc, info, ref, w) {
    var kind = ref.slice(0, 1), id = ref.slice(2), found, lim, wide = 0;
    if (kind === "f") return withLeast(info.fixed[id] || null);
    if (kind === "b") {
      found = doc.blocks.filter(function (b) { return b.id === id; })[0];
      return found ? withLeast(info.kinds[found.kind]) : null;
    }
    found = doc.groups.filter(function (g) { return g.id === id; })[0];
    if (!found) return null;
    found.members.forEach(function (m) {
      var b = doc.blocks.filter(function (x) { return x.id === m; })[0];
      if (b) wide = Math.max(wide, info.kinds[b.kind].min[0]);
    });
    wide = Math.max(wide, 248); // at least 3 columns wide, as the server does
    var most = function (o) { return Math.max.apply(null, Object.keys(o).map(function (k) { return o[k]; })); };
    var high = function (at) { return Math.max(56, D.Layouts.measure ? Math.ceil(D.Layouts.measure(doc, id, at) / SNAP) * SNAP : 0); };
    var defW = Math.max(wide, 328);
    w = Math.max(w || defW, wide);
    lim = {
      min: [wide, high(w)],
      max: [most(info.grid.width), Math.min(Math.max(most(info.grid.height), most(info.grid.review_height)), 760)],
      def: [defW, high(defW)],
      least: [wide, high(wide)],
    };
    return lim;
  }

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
      var t = find(arr, ref), box = area(info.grid, page, device), c, lim = t && limits(doc, info, ref);
      if (!t || !lim) return;
      c = { x: t.x, y: t.y, w: clamp(t.w, lim.min[0], Math.min(lim.max[0], box.w)) };
      lim = limits(doc, info, ref, c.w);
      c.h = clamp(t.h, lim.min[1], Math.min(lim.max[1], box.h));
      if (c.x + c.w > box.w) c.x = box.w - c.w;
      if (c.y + c.h > box.h) c.y = box.h - c.h;
      if (blocked(arr, c, box, ref)) {
        arr.splice(arr.indexOf(t), 1); // grow it where it stands, else in the first free spot, else it leaves
        var free = firstFree(arr, c.w, c.h, box);
        if (free) arr.push({ ref: ref, x: free.x, y: free.y, w: c.w, h: c.h });
      } else { t.x = c.x; t.y = c.y; t.w = c.w; t.h = c.h; }
    });
  }

  // Every group's tile inside its limits (a Run-flow edit can make a group's limits grow).
  function refitGroups(doc, info) {
    doc.groups.forEach(function (g) { fitRef(doc, "g:" + g.id, info); });
  }

  // Where a new tile goes in `arr`: each of `sizes` (default, then least) in the first free spot above the
  // safe height of the area (what a tablet still shows big enough); only when none is there, the same below it.
  function place(arr, sizes, box, fromY, gap) {
    var tops = box.safe && box.safe < box.h ? [{ w: box.w, h: box.safe }, box] : [box], i, j, s;
    for (i = 0; i < tops.length; i++) {
      for (j = 0; j < sizes.length; j++) {
        s = scan(arr, sizes[j][0], sizes[j][1], tops[i], fromY, gap);
        if (s) return { x: s.x, y: s.y, w: sizes[j][0], h: sizes[j][1] };
      }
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

  // The Stretches tile of a Line screen follows the run clock: right below it with an 8 px gap, as wide (the server does the same
  // when it reads a screen, rescue/judge/layouts.py repair_stretches). `unit` is the clock with the tile below it,
  // the rectangle the clock moves and resizes as one.
  var CLOCK = "f:sc_clock", STRIP = "f:sc_stretches";
  function unit(arr, ref, c) {
    var strip = ref === CLOCK ? find(arr, STRIP) : null;
    return strip ? { x: c.x, y: c.y, w: c.w, h: c.h + 8 + strip.h } : c;
  }
  // Does the clock at `c` (with its Stretches tile) sit on another tile or outside the tile area?
  function blockedMove(arr, ref, c, box) {
    var strip = ref === CLOCK ? find(arr, STRIP) : null, r = unit(arr, ref, c);
    return arr.some(function (t) { return t.ref !== ref && t.ref !== (strip && STRIP) && overlap(t, r); })
      || r.x < 0 || r.y < 0 || r.w < 1 || r.x + r.w > box.w || r.y + r.h > box.h;
  }
  // The Stretches tile put below the clock (the other tiles as they are: callers check the room with blockedMove).
  function pinStretches(arr) {
    var clock = find(arr, CLOCK), strip = find(arr, STRIP);
    if (!clock || !strip) return;
    strip.x = clock.x; strip.y = clock.y + clock.h + 8; strip.w = clock.w;
  }

  // `reflow` with the Stretches tile kept under the clock: the two are packed as one tile, then told apart again.
  function reflowWithStretches(src, box, limitsOf, full) {
    var strip = find(src, STRIP), extra = strip ? strip.h + 8 : 0, result;
    if (!strip) return reflow(src, box, limitsOf, full);
    result = reflow(src.filter(function (t) { return t.ref !== STRIP; }).map(function (t) {
      return t.ref === CLOCK ? { ref: t.ref, x: t.x, y: t.y, w: t.w, h: t.h + extra } : t;
    }), box, function (ref, w) {
      var lim = limitsOf(ref, w);
      return ref === CLOCK && lim ? { min: [lim.min[0], lim.min[1] + extra], max: [lim.max[0], lim.max[1] + extra], def: lim.def, least: [lim.least[0], lim.least[1] + extra] } : lim;
    }, full);
    var clock = find(result.tiles, CLOCK);
    if (clock) {
      clock.h -= extra;
      result.tiles.push({ ref: STRIP, x: clock.x, y: clock.y + clock.h + 8, w: clock.w, h: extra - 8 });
    }
    return result;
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
    measure: null,
    reflowWithStretches: reflowWithStretches, unit: unit, blockedMove: blockedMove, pinStretches: pinStretches, STRIP: STRIP,
    SNAP: SNAP, DEVICES: DEVICES, PAGES: PAGES, clamp: clamp, snap: snap, area: area, edges: edges, magnet: magnet,
    overlap: overlap, find: find, blocked: blocked, firstFree: firstFree, arrangement: arrangement,
    limits: limits, removeRef: removeRef, fitRef: fitRef, refitGroups: refitGroups, spot: spot, reflow: reflow,
  };
})();
