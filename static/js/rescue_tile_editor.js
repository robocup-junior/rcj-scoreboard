/* The Line tile editor's drawing area: a paint program on a 300 mm tile (black strokes on white,
 * plus the green intersection markers of rules 3.6). The strokes are the stored drawing
 * ({size_mm, strokes: [{kind, width, points}]}, see rescue/maps/tile_library/drawing.py), kept in
 * the form's hidden "drawing" field; the sides the line joins come from the server, which reads
 * them off the strokes (connections.py) and draws the preview the way a map will.
 *
 * Keyboard: a letter picks a tool, the arrow keys move a cross over the tile, Space places a point.
 */
(function () {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var SIZE = 300, GRID = 10, MARKER = 25, MIN_STEP = 2.5;
  var MAX_POINTS = 500, MAX_STROKES = 500, MAX_MARKERS = 16, MAX_HISTORY = 200;
  var TOOLS = { p: 'pen', l: 'line', a: 'arc', b: 'polyline', m: 'marker', e: 'eraser' };
  var HINTS = {
    pen: 'Pen: drag over the tile.',
    line: 'Line: click the two ends.',
    arc: 'Arc: click its start, a point on it, then its end.',
    polyline: 'Polyline: click each corner; Enter or a double click finishes.',
    marker: 'Marker: click beside the line, just before the intersection.',
    eraser: 'Eraser: click or drag over a stroke to remove it.'
  };

  function svgEl(name, attrs, parent) {
    var node = document.createElementNS(NS, name);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    if (parent) { parent.appendChild(node); }
    return node;
  }
  function round2(v) { return Math.round(v * 100) / 100; }
  function clamp(v) { return Math.max(0, Math.min(SIZE, v)); }
  function same(a, b) { return a[0] === b[0] && a[1] === b[1]; }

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
  function strokeD(s) {
    var p = s.points, d = 'M' + p[0][0] + ' ' + p[0][1];
    if (s.kind !== 'arc') {
      return d + p.slice(1).map(function (q) { return 'L' + q[0] + ' ' + q[1]; }).join('');
    }
    var g = arcGeom(p[0], p[1], p[2]);
    return d + 'A' + g.r + ' ' + g.r + ' 0 ' + (g.large ? 1 : 0) + ' ' + (g.clockwise ? 1 : 0) +
      ' ' + p[2][0] + ' ' + p[2][1];
  }
  function polyline(s) {
    if (s.kind !== 'arc') { return s.points; }
    var p = s.points, g = arcGeom(p[0], p[1], p[2]);
    var n = Math.max(2, Math.ceil(g.r * Math.abs(g.sweep) / 3)), out = [];
    for (var i = 0; i <= n; i++) {
      var t = g.start + g.sweep * i / n;
      out.push([g.cx + g.r * Math.cos(t), g.cy + g.r * Math.sin(t)]);
    }
    return out;
  }
  function segDist(p, a, b) {
    var dx = b[0] - a[0], dy = b[1] - a[1], len = dx * dx + dy * dy;
    var t = len ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len)) : 0;
    return Math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy);
  }
  function hit(s, p) {
    if (s.kind === 'marker') {
      return Math.abs(p[0] - s.points[0][0]) <= MARKER / 2 + 2 && Math.abs(p[1] - s.points[0][1]) <= MARKER / 2 + 2;
    }
    var line = polyline(s);
    for (var i = 1; i < line.length; i++) {
      if (segDist(p, line[i - 1], line[i]) <= s.width / 2 + 2) { return true; }
    }
    return false;
  }
  // A marker heads for the middle of the tile from the nearest side (0 right, 90 down, 180 left, 270 up).
  function markerAngle(p) {
    var d = [p[0], p[1], SIZE - p[0], SIZE - p[1]], angles = [0, 90, 180, 270];
    return angles[d.indexOf(Math.min.apply(null, d))];
  }

  function init(root) {
    var svg = root.querySelector('[data-canvas]');
    var form = root.closest('form');
    var field = form.querySelector('[name=drawing]');
    var widthInput = root.querySelector('[data-width]');
    var snapBox = root.querySelector('[data-snap]');
    var statusEl = root.querySelector('[data-status]');
    var joinsEl = root.querySelector('[data-joins]');
    var previewEl = root.querySelector('[data-preview]');
    var csrf = form.querySelector('[name=csrfmiddlewaretoken]');
    var tool = 'line', pending = [], cursor = [150, 150];
    var strokes = [], past = [], future = [], erasing = false, recorded = false, dragging = false, previewTimer = 0, previewSeq = 0;

    try { strokes = JSON.parse(field.value).strokes || []; } catch (e) { strokes = []; }

    var defs = svgEl('defs', {}, svg);
    var pattern = svgEl('pattern', { id: 'tile-editor-grid', width: GRID, height: GRID, patternUnits: 'userSpaceOnUse' }, defs);
    svgEl('path', { d: 'M' + GRID + ' 0V' + GRID + 'H0', fill: 'none', stroke: '#e8e2dc', 'stroke-width': 0.5 }, pattern);
    var grid = svgEl('rect', { width: SIZE, height: SIZE, fill: 'url(#tile-editor-grid)', 'pointer-events': 'none' }, svg);
    [[0, 150], [150, 0], [300, 150], [150, 300]].forEach(function (m) {
      svgEl('circle', { cx: m[0], cy: m[1], r: 5, fill: 'none', stroke: '#b54213', 'stroke-width': 1, 'pointer-events': 'none' }, svg);
    });
    var linesG = svgEl('g', { fill: 'none', stroke: '#000', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, svg);
    var markersG = svgEl('g', {}, svg);
    var overlay = svgEl('g', { 'pointer-events': 'none' }, svg);

    function say(text, isError) {
      statusEl.textContent = text;
      statusEl.classList.toggle('is-error', !!isError);
    }
    function snap(p) {
      var q = [clamp(p[0]), clamp(p[1])];
      if (snapBox.checked) { q = q.map(function (v) { return Math.round(v / GRID) * GRID; }); }
      return q.map(round2);
    }
    function width() {
      var w = parseFloat(widthInput.value);
      return isNaN(w) ? 15 : Math.max(10, Math.min(20, w));
    }

    function renderStrokes() {
      linesG.textContent = '';
      markersG.textContent = '';
      strokes.forEach(function (s) {
        if (s.kind === 'marker') {
          var p = s.points[0];
          var g = svgEl('g', { transform: 'translate(' + p[0] + ' ' + p[1] + ') rotate(' + s.angle + ')' }, markersG);
          svgEl('rect', { x: -MARKER / 2, y: -MARKER / 2, width: MARKER, height: MARKER, fill: '#00a551' }, g);
          svgEl('path', { d: 'M-6 0H6M2 -4L6 0L2 4', fill: 'none', stroke: '#fff', 'stroke-width': 1.5 }, g);
        } else {
          svgEl('path', { d: strokeD(s), 'stroke-width': s.width, 'data-stroke': s.kind }, linesG);
        }
      });
    }
    function renderOverlay() {
      overlay.textContent = '';
      var pts = pending.concat(tool === 'eraser' || tool === 'marker' ? [] : [cursor]);
      if (pending.length) {
        svgEl('polyline', { points: pts.map(function (p) { return p.join(','); }).join(' '), fill: 'none',
          stroke: '#b54213', 'stroke-width': 2, 'stroke-dasharray': '4 3' }, overlay);
        pending.forEach(function (p) { svgEl('circle', { cx: p[0], cy: p[1], r: 3, fill: '#b54213' }, overlay); });
      }
      svgEl('path', { d: 'M' + (cursor[0] - 6) + ' ' + cursor[1] + 'H' + (cursor[0] + 6) + 'M' + cursor[0] + ' ' +
        (cursor[1] - 6) + 'V' + (cursor[1] + 6), stroke: '#b54213', 'stroke-width': 1 }, overlay);
    }

    function preview() {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(function () {
        var seq = ++previewSeq;
        fetch(root.dataset.previewUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf ? csrf.value : '' },
          body: JSON.stringify({ drawing: { size_mm: SIZE, strokes: strokes } })
        }).then(function (r) { return r.json().then(function (data) { return { ok: r.ok, data: data }; }); })
          .then(function (res) {
            if (seq !== previewSeq) { return; }
            if (res.ok) {
              previewEl.innerHTML = res.data.svg;
              joinsEl.textContent = res.data.joins;
            } else {
              say(res.data.error, true);
            }
          });
      }, 150);
    }
    function changed() {
      field.value = JSON.stringify({ size_mm: SIZE, strokes: strokes });
      renderStrokes();
      renderOverlay();
      root.querySelector('[data-action=undo]').disabled = !past.length;
      root.querySelector('[data-action=redo]').disabled = !future.length;
      preview();
    }
    function record() {
      past.push(JSON.stringify(strokes));
      if (past.length > MAX_HISTORY) { past.shift(); }
      future = [];
    }
    function add(stroke) {
      if (strokes.length >= MAX_STROKES) { say('A drawing has at most ' + MAX_STROKES + ' strokes.', true); return false; }
      record();
      strokes.push(stroke);
      changed();
      return true;
    }

    function setTool(name) {
      tool = name;
      pending = [];
      root.querySelectorAll('[data-tool]').forEach(function (b) {
        var on = b.dataset.tool === name;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      say(HINTS[name]);
      renderOverlay();
    }

    function finish() {
      var kind = tool === 'pen' || tool === 'polyline' ? 'polyline' : null;
      if (!kind || pending.length < 2) {
        if (pending.length) { say('A polyline needs at least two points.', true); }
        return;
      }
      add({ kind: 'polyline', width: width(), points: pending });
      pending = [];
      say(HINTS[tool]);
      renderOverlay();
    }
    function erase(p) {
      for (var i = strokes.length - 1; i >= 0; i--) {
        if (hit(strokes[i], p)) {
          if (!recorded) { record(); recorded = true; }
          strokes.splice(i, 1);
          changed();
          return;
        }
      }
    }
    function place(p) {
      if (tool === 'eraser') { recorded = false; erase(p); return; }
      if (tool === 'marker') {
        if (strokes.filter(function (s) { return s.kind === 'marker'; }).length >= MAX_MARKERS) {
          say('A drawing has at most ' + MAX_MARKERS + ' markers.', true);
          return;
        }
        add({ kind: 'marker', points: [p], angle: markerAngle(p) });
        return;
      }
      if (pending.length && same(pending[pending.length - 1], p)) { return; }
      if (pending.length >= MAX_POINTS) { say('A stroke has at most ' + MAX_POINTS + ' points.', true); return; }
      pending.push(p);
      if (tool === 'line' && pending.length === 2) {
        add({ kind: 'line', width: width(), points: pending });
        pending = [];
      } else if (tool === 'arc' && pending.length === 3) {
        if (!arcGeom(pending[0], pending[1], pending[2])) {
          say('The three points are in a straight line: pick a point off the line.', true);
          pending.pop();
        } else {
          add({ kind: 'arc', width: width(), points: pending });
          pending = [];
        }
      }
      renderOverlay();
    }

    function point(e) {
      var box = svg.getBoundingClientRect();
      return snap([(e.clientX - box.left) / box.width * SIZE, (e.clientY - box.top) / box.height * SIZE]);
    }
    svg.addEventListener('pointerdown', function (e) {
      if (e.button) { return; }
      svg.focus({ preventScroll: true });
      svg.setPointerCapture(e.pointerId);
      cursor = point(e);
      if (tool === 'pen') { pending = []; dragging = true; }
      if (tool === 'eraser') { erasing = true; recorded = false; erase(cursor); return; }
      place(cursor);
    });
    svg.addEventListener('pointermove', function (e) {
      cursor = point(e);
      if (erasing) { erase(cursor); }
      if (dragging) {
        var last = pending[pending.length - 1];
        if (!last || Math.hypot(cursor[0] - last[0], cursor[1] - last[1]) >= MIN_STEP) {
          if (pending.length < MAX_POINTS && !(last && same(last, cursor))) { pending.push(cursor); }
        }
      }
      renderOverlay();
    });
    svg.addEventListener('pointerup', function () {
      erasing = false;
      if (dragging) { dragging = false; finish(); }
    });
    svg.addEventListener('dblclick', function () { if (tool === 'polyline') { finish(); } });

    snapBox.addEventListener('change', function () {
      grid.setAttribute('visibility', snapBox.checked ? 'visible' : 'hidden');
    });

    function transform(move, turn) {
      if (!strokes.length) { return; }
      record();
      strokes = strokes.map(function (s) {
        var out = { kind: s.kind, points: s.points.map(move).map(function (q) { return q.map(round2); }) };
        if (s.kind === 'marker') { out.angle = turn(s.angle); } else { out.width = s.width; }
        return out;
      });
      changed();
    }
    var ACTIONS = {
      'mirror-x': function () { transform(function (p) { return [SIZE - p[0], p[1]]; }, function (a) { return (540 - a) % 360; }); },
      'mirror-y': function () { transform(function (p) { return [p[0], SIZE - p[1]]; }, function (a) { return (360 - a) % 360; }); },
      rotate: function () { transform(function (p) { return [SIZE - p[1], p[0]]; }, function (a) { return (a + 90) % 360; }); },
      undo: function () {
        if (!past.length) { return; }
        future.push(JSON.stringify(strokes));
        strokes = JSON.parse(past.pop());
        pending = [];
        changed();
      },
      redo: function () {
        if (!future.length) { return; }
        past.push(JSON.stringify(strokes));
        strokes = JSON.parse(future.pop());
        pending = [];
        changed();
      },
      clear: function () {
        if (!strokes.length) { return; }
        record();
        strokes = [];
        changed();
      }
    };
    root.querySelectorAll('[data-tool]').forEach(function (b) {
      b.addEventListener('click', function () { setTool(b.dataset.tool); });
    });
    root.querySelectorAll('[data-action]').forEach(function (b) {
      b.addEventListener('click', function () { ACTIONS[b.dataset.action](); });
    });

    var KEY_ACTIONS = { h: 'mirror-x', v: 'mirror-y', r: 'rotate' };
    var ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    root.addEventListener('keydown', function (e) {
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName) || e.altKey) { return; }
      var key = e.key.toLowerCase();
      if (e.ctrlKey || e.metaKey) {
        if (key === 'z') { ACTIONS[e.shiftKey ? 'redo' : 'undo'](); } else if (key === 'y') { ACTIONS.redo(); } else { return; }
        e.preventDefault();
        return;
      }
      if (e.target === svg && ARROWS[e.key]) {
        var step = (e.shiftKey ? 5 : 1) * GRID;
        cursor = [clamp(cursor[0] + ARROWS[e.key][0] * step), clamp(cursor[1] + ARROWS[e.key][1] * step)];
        renderOverlay();
      } else if (e.target === svg && e.key === ' ') {
        place(snap(cursor));
      } else if (e.target === svg && e.key === 'Enter') {
        finish();
      } else if (e.key === 'Escape') {
        pending = [];
        dragging = false;
        renderOverlay();
      } else if (TOOLS[key]) {
        setTool(TOOLS[key]);
      } else if (KEY_ACTIONS[key]) {
        ACTIONS[KEY_ACTIONS[key]]();
      } else if (key === 's') {
        snapBox.click();
      } else {
        return;
      }
      e.preventDefault();
    });

    setTool('line');
    changed();
  }

  document.querySelectorAll('[data-tile-editor]').forEach(init);
})();
