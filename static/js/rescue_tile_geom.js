/* The tile editor's geometry that has a Python twin: the circle arc through three points, a shape as a
 * polyline, and where a green marker snaps and which way it turns (snapMarker, the twin of
 * rescue/maps/tile_library/markers.py snap_marker; both are proven on
 * rescue/tests/fixtures/marker_snap.json). Pure: no page, no state. window.RCJTileGeom. */
(function () {
  'use strict';

  var SIZE = 300, MARKER = 25, SNAP_MM = 15, CONTACT_MM = 0.5;
  var CENTRE = [SIZE / 2, SIZE / 2];

  // The circle arc a -> b -> c: centre, radius, where it starts, how far it turns (signed).
  function arcGeom(a, b, c) {
    var d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]));
    if (Math.abs(d) < 1e-9) { return null; }
    var sa = a[0] * a[0] + a[1] * a[1], sb = b[0] * b[0] + b[1] * b[1], sc = c[0] * c[0] + c[1] * c[1];
    var cx = (sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d;
    var cy = (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d;
    var clockwise = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) > 0;
    var start = Math.atan2(a[1] - cy, a[0] - cx);
    var turn = Math.atan2(c[1] - cy, c[0] - cx) - start;
    var tau = 2 * Math.PI;
    var mag = ((clockwise ? turn : -turn) % tau + tau) % tau;
    return { cx: cx, cy: cy, r: Math.hypot(a[0] - cx, a[1] - cy), start: start,
             sweep: clockwise ? mag : -mag, clockwise: clockwise, large: mag > Math.PI };
  }
  // A shape as a polyline: an arc in chords of about 3 mm, an area closed.
  function polyline(s) {
    if (s.kind !== 'arc') { return s.kind === 'area' ? s.points.concat([s.points[0]]) : s.points; }
    var p = s.points, g = arcGeom(p[0], p[1], p[2]);
    var n = Math.max(2, Math.ceil(g.r * Math.abs(g.sweep) / 3)), out = [p[0]];
    for (var i = 1; i < n; i++) {
      var t = g.start + g.sweep * i / n;
      out.push([g.cx + g.r * Math.cos(t), g.cy + g.r * Math.sin(t)]);
    }
    out.push(p[2]);
    return out;
  }

  function shapeD(s) {
    var p = s.points, d = 'M' + p[0][0] + ' ' + p[0][1];
    if (s.kind === 'arc') {
      var g = arcGeom(p[0], p[1], p[2]);
      if (g) {
        return d + 'A' + g.r + ' ' + g.r + ' 0 ' + (g.large ? 1 : 0) + ' ' +
          (g.clockwise ? 1 : 0) + ' ' + p[2][0] + ' ' + p[2][1];
      }
    }
    d += p.slice(1).map(function (q) { return 'L' + q[0] + ' ' + q[1]; }).join('');
    return s.kind === 'area' ? d + 'Z' : d;
  }

  function dist(a, b) { return Math.hypot(a[0] - b[0], a[1] - b[1]); }
  function cross(o, a, b) { return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]); }
  function near(p, a, b) {
    var dx = b[0] - a[0], dy = b[1] - a[1], len = dx * dx + dy * dy;
    var t = len === 0 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len));
    return [a[0] + t * dx, a[1] + t * dy];
  }
  function nearest(p, geom) {
    var best = [Infinity, null];
    for (var i = 1; i < geom.length; i++) {
      var q = near(p, geom[i - 1], geom[i]), d = dist(p, q);
      if (d < best[0]) { best = [d, q]; }
    }
    return best;
  }
  function crossing(a, b, c, d) {
    if (cross(a, b, c) * cross(a, b, d) < 0 && cross(c, d, a) * cross(c, d, b) < 0) {
      var t = cross(c, d, a) / (cross(c, d, a) - cross(c, d, b));
      return [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
    }
    return null;
  }
  function round2(v) { return Math.round(v * 100) / 100; }
  function clamp(v) { return Math.min(Math.max(round2(v), 0), SIZE); }
  function isTrack(s) { return s.kind !== 'marker' && s.kind !== 'area' && s.colour !== '#ffffff'; }

  // Where one line crosses another or ends on the side of another (an end meeting an end is a join).
  function junctions(lines) {
    var out = [];
    for (var i = 0; i < lines.length; i++) {
      for (var j = i + 1; j < lines.length; j++) {
        var sa = lines[i][0], ga = lines[i][1], sb = lines[j][0], gb = lines[j][1];
        var reach = (sa.width + sb.width) / 2 + CONTACT_MM;
        for (var x = 1; x < ga.length; x++) {
          for (var y = 1; y < gb.length; y++) {
            var c = crossing(ga[x - 1], ga[x], gb[y - 1], gb[y]);
            if (c) { out.push(c); }
          }
        }
        [[gb[0], ga, sa.width], [gb[gb.length - 1], ga, sa.width],
         [ga[0], gb, sb.width], [ga[ga.length - 1], gb, sb.width]].forEach(function (t) {
          var r = nearest(t[0], t[1]), other = t[1];
          var ends = Math.min(dist(r[1], other[0]), dist(r[1], other[other.length - 1]));
          if (r[0] <= reach && ends > t[2]) { out.push(r[1]); }
        });
      }
    }
    return out;
  }

  // The unit direction of a shape's line at q, on the chord a-b of its polyline: the exact tangent of the
  // circle for an arc, the direction of the segment otherwise.
  function tangentAt(s, q, a, b) {
    if (s.kind === 'arc') {
      var g = arcGeom(s.points[0], s.points[1], s.points[2]);
      var theta = Math.atan2(q[1] - g.cy, q[0] - g.cx), sign = g.clockwise ? 1 : -1;
      return [-Math.sin(theta) * sign, Math.cos(theta) * sign];
    }
    var len = dist(a, b);
    return [(b[0] - a[0]) / len, (b[1] - a[1]) / len];
  }

  // {point, angle, side} of a marker placed with the pointer at p, or null when no line is near. The
  // marker's sides lie along the line (its tangent there), and angle (degrees, 0 right, 90 down) is that
  // direction turned to face the nearest junction, or the middle of the tile when there is none.
  function snapMarker(shapes, p) {
    var lines = shapes.filter(isTrack).map(function (s) { return [s, polyline(s)]; });
    var best = null;
    lines.forEach(function (l) {
      for (var i = 1; i < l[1].length; i++) {
        if (dist(l[1][i - 1], l[1][i]) === 0) continue;
        var q = near(p, l[1][i - 1], l[1][i]), gap = dist(p, q) - l[0].width / 2;
        if (!best || gap < best.gap) { best = { gap: gap, near: q, a: l[1][i - 1], b: l[1][i], shape: l[0] }; }
      }
    });
    if (!best || best.gap > SNAP_MM) { return null; }
    var t = tangentAt(best.shape, best.near, best.a, best.b);
    var js = junctions(lines), target = CENTRE;
    js.forEach(function (j, k) { if (k === 0 || dist(j, best.near) < dist(target, best.near)) { target = j; } });
    function toward(h) { return h[0] * (target[0] - best.near[0]) + h[1] * (target[1] - best.near[1]); }
    var back = [-t[0], -t[1]];
    var heading = toward(back) > toward(t) ? back : t;
    var normal = [-t[1], t[0]];
    if ((p[0] - best.near[0]) * normal[0] + (p[1] - best.near[1]) * normal[1] < 0) { normal = [-normal[0], -normal[1]]; }
    var hand = heading[0] * normal[1] - heading[1] * normal[0];
    var out = best.shape.width / 2 + MARKER / 2;
    var angle = Math.round(((Math.atan2(heading[1], heading[0]) * 180 / Math.PI) % 360 + 360) % 360 * 10) / 10;
    return {
      point: [clamp(best.near[0] + normal[0] * out), clamp(best.near[1] + normal[1] * out)],
      angle: angle >= 360 ? 0 : angle,
      side: hand < 0 ? 'left' : 'right'
    };
  }

  // The nearest multiple of `size` mm, per coordinate (the editor's snap).
  function snapToGrid(p, size) {
    return p.map(function (v) { return round2(Math.round(v / size) * size); });
  }

  window.RCJTileGeom = { arcGeom: arcGeom, polyline: polyline, shapeD: shapeD, snapMarker: snapMarker, snapToGrid: snapToGrid };
})();
