/* The judge screen designer: the tile arrangements of the screen document and what can be done to them.
 * Pure functions on `doc.layouts[page][device]` (a list of {ref, x, y, w, h} on a 12-column grid), no DOM.
 * The limits are the server's (rescue/judge/tiles.py, read from `bundle.tiles`); the server still
 * refuses an invalid arrangement, these functions never produce one: no overlap, inside the grid,
 * inside the limits of the tile's ref. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var COLS = 12;
  var DEVICES = ["land", "port", "phone"];
  var PAGES = ["start", "scoring", "review"];

  function clamp(n, lo, hi) { return Math.max(lo, Math.min(n, hi)); }

  function overlap(a, b) {
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  }

  function find(arr, ref) { return arr.filter(function (t) { return t.ref === ref; })[0] || null; }

  // Does the rectangle `c` leave the grid or sit on a tile other than `ignore`?
  function blocked(arr, c, rows, ignore) {
    if (c.x < 0 || c.y < 0 || c.w < 1 || c.h < 1 || c.x + c.w > COLS || c.y + c.h > rows) return true;
    return arr.some(function (t) { return t.ref !== ignore && overlap(t, c); });
  }

  function firstFree(arr, w, h, rows) {
    for (var y = 0; y + h <= rows; y++) {
      for (var x = 0; x + w <= COLS; x++) {
        if (!blocked(arr, { x: x, y: y, w: w, h: h }, rows)) return { x: x, y: y };
      }
    }
    return null;
  }

  // The arrangement of a page for a device; null when it has none (the judge then stacks the landscape one).
  function arrangement(doc, page, device) {
    var p = doc.layouts && doc.layouts[page];
    return (p && p[device]) || null;
  }

  // The limits {min, max, def} of a tile's ref, as tiles.limits on the server computes them.
  function limits(doc, info, ref) {
    var kind = ref.slice(0, 1), id = ref.slice(2), found;
    if (kind === "f") return info.fixed[id] || null;
    if (kind === "b") {
      found = doc.blocks.filter(function (b) { return b.id === id; })[0];
      return found ? info.kinds[found.kind] : null;
    }
    found = doc.groups.filter(function (g) { return g.id === id; })[0];
    if (!found) return null;
    var rep = D.Flow && D.Flow.repeatOf(doc, found.id), h = rep === "stretch" || rep === "tile" ? 1 : 0; // a group repeated per stretch or tile draws its heading
    found.members.forEach(function (m) {
      var b = doc.blocks.filter(function (x) { return x.id === m; })[0];
      if (b) h += info.kinds[b.kind].min[1];
    });
    h = Math.min(Math.max(h, 2), 12);
    return { min: [3, h], max: [12, 12], def: [4, h] };
  }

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

  // The limits of `ref` changed (a group got another member): bring each of its tiles inside them. A
  // tile that cannot grow where it sits goes from that arrangement (the Checks note it).
  function fitRef(doc, ref, lim, grid) {
    eachArrangement(doc, function (arr, page, device) {
      var t = find(arr, ref), c, rows = page === "review" ? grid.review_rows : grid.rows;
      if (!t) return;
      c = {
        x: t.x, y: t.y,
        w: clamp(t.w, lim.min[0], lim.max[0]),
        h: clamp(t.h, lim.min[1], lim.max[1]),
      };
      if (c.x + c.w > COLS) c.x = COLS - c.w;
      if (c.y + c.h > rows[device]) c.y = rows[device] - c.h;
      if (blocked(arr, c, rows[device], ref)) {
        arr.splice(arr.indexOf(t), 1); // grow it where it stands, else in the first free spot, else it leaves
        var free = firstFree(arr, c.w, c.h, rows[device]);
        if (free) arr.push({ ref: ref, x: free.x, y: free.y, w: c.w, h: c.h });
      } else { t.x = c.x; t.y = c.y; t.w = c.w; t.h = c.h; }
    });
  }

  // Every group's tile inside its limits (a Run-flow edit can make a group's limits grow).
  function refitGroups(doc, info) {
    doc.groups.forEach(function (g) {
      var lim = limits(doc, info, "g:" + g.id);
      if (lim) fitRef(doc, "g:" + g.id, lim, info.grid);
    });
  }

  // Where a new tile of `ref` goes in `arr`: its default size in the first free spot, else its smallest.
  function spot(arr, lim, rows) {
    var s = firstFree(arr, lim.def[0], lim.def[1], rows);
    if (s) return { x: s.x, y: s.y, w: lim.def[0], h: lim.def[1] };
    s = firstFree(arr, lim.min[0], lim.min[1], rows);
    return s ? { x: s.x, y: s.y, w: lim.min[0], h: lim.min[1] } : null;
  }

  // The landscape arrangement packed into another device's grid. The tiles keep their reading order
  // (top to bottom, left to right) and their limits; a phone gives each the full width. Fixed tiles
  // are never left out: when reading order leaves no room for one, the fixed tiles go first.
  function reflow(src, device, rows, limitsOf) {
    var order = src.slice().sort(function (a, b) { return a.y - b.y || a.x - b.x; });
    function pack(fixedFirst) {
      var out = [], left = [], cursor = 0, list = order;
      if (fixedFirst) {
        list = order.filter(function (t) { return t.ref[0] === "f"; }).concat(order.filter(function (t) { return t.ref[0] !== "f"; }));
      }
      list.forEach(function (t) {
        var lim = limitsOf(t.ref), w, h, s, from;
        if (!lim) return;
        w = device === "phone" ? lim.max[0] : t.w;
        w = clamp(w, lim.min[0], lim.max[0]);
        h = clamp(t.h, lim.min[1], lim.max[1]);
        for (from = cursor; from >= 0 && !s; from = from > 0 ? 0 : -1) {
          s = firstFreeFrom(out, w, h, rows, from) || firstFreeFrom(out, lim.min[0], lim.min[1], rows, from);
          if (s) { w = s.w; h = s.h; }
        }
        if (!s) { left.push(t.ref); return; }
        out.push({ ref: t.ref, x: s.x, y: s.y, w: w, h: h });
        if (!fixedFirst) cursor = s.y;
      });
      return { tiles: out, left: left };
    }
    var result = pack(false), lost = result.left.some(function (r) { return r[0] === "f"; });
    return lost ? pack(true) : result;
  }

  function firstFreeFrom(arr, w, h, rows, fromY) {
    for (var y = fromY; y + h <= rows; y++) {
      for (var x = 0; x + w <= COLS; x++) {
        if (!blocked(arr, { x: x, y: y, w: w, h: h }, rows)) return { x: x, y: y, w: w, h: h };
      }
    }
    return null;
  }

  // The Stretches tile of a Line screen follows the run clock: right below it, as wide, 2 rows or more (the
  // server does the same when it reads a screen, rescue/judge/layouts.py repair_stretches). `unit` is the clock
  // with the tile below it, the rectangle the clock moves and resizes as one.
  var CLOCK = "f:sc_clock", STRIP = "f:sc_stretches";
  function unit(arr, ref, c) {
    var strip = ref === CLOCK ? find(arr, STRIP) : null;
    return strip ? { x: c.x, y: c.y, w: c.w, h: c.h + strip.h } : c;
  }
  // Does the clock at `c` (with its Stretches tile) sit on another tile or outside the grid?
  function blockedMove(arr, ref, c, rows) {
    var strip = ref === CLOCK ? find(arr, STRIP) : null, r = unit(arr, ref, c);
    return arr.some(function (t) { return t.ref !== ref && t.ref !== (strip && STRIP) && overlap(t, r); })
      || r.x < 0 || r.y < 0 || r.w < 1 || r.x + r.w > COLS || r.y + r.h > rows;
  }
  // The Stretches tile put below the clock (the other tiles as they are: callers check the room with blockedMove).
  function pinStretches(arr) {
    var clock = find(arr, CLOCK), strip = find(arr, STRIP);
    if (!clock || !strip) return;
    strip.x = clock.x; strip.y = clock.y + clock.h; strip.w = clock.w;
  }

  // `reflow` with the Stretches tile kept under the clock: the two are packed as one tile, then told apart again.
  function reflowWithStretches(src, device, rows, limitsOf) {
    var strip = find(src, STRIP), extra = strip ? strip.h : 0, result;
    if (!strip) return reflow(src, device, rows, limitsOf);
    result = reflow(src.filter(function (t) { return t.ref !== STRIP; }).map(function (t) {
      return t.ref === CLOCK ? { ref: t.ref, x: t.x, y: t.y, w: t.w, h: t.h + extra } : t;
    }), device, rows, function (ref) {
      var lim = limitsOf(ref);
      return ref === CLOCK && lim ? { min: [lim.min[0], lim.min[1] + extra], max: [lim.max[0], lim.max[1] + extra], def: lim.def } : lim;
    });
    var clock = find(result.tiles, CLOCK);
    if (clock) {
      clock.h -= extra;
      result.tiles.push({ ref: STRIP, x: clock.x, y: clock.y + clock.h, w: clock.w, h: extra });
    }
    return result;
  }

  D.Layouts = {
    reflowWithStretches: reflowWithStretches, unit: unit, blockedMove: blockedMove, pinStretches: pinStretches, STRIP: STRIP,
    COLS: COLS, DEVICES: DEVICES, PAGES: PAGES, clamp: clamp,
    overlap: overlap, find: find, blocked: blocked, firstFree: firstFree, arrangement: arrangement,
    limits: limits, removeRef: removeRef, fitRef: fitRef, refitGroups: refitGroups, spot: spot, reflow: reflow,
  };
})();
