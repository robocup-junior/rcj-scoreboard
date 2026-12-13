/* The Line tile editor's drawing area: a paint program on a 300 mm tile. The shapes are the stored
 * design ([{kind, colour, width, points}], see rescue/maps/tile_library/drawing.py), kept in the
 * form's hidden "shapes" field; the server reads the edge points, what joins and the problems off
 * them (connections.py) and the page shows them live: dots on the tile's border, a sentence, a list.
 *
 * Keyboard: a letter picks a tool, the arrow keys move a cross over the tile, Space places a point.
 */
(function () {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var SIZE = 300, PAD = 12, GRID = 10, MARKER = 25, MIN_STEP = 2.5, EDGE_MAGNET = 4;
  var MAX_POINTS = 500, MAX_SHAPES = 500, MAX_MARKERS = 16, MAX_HISTORY = 200;
  var GREEN = '#00a551', BLACK = '#000000';
  var TOOLS = { p: 'pen', b: 'polyline', l: 'line', a: 'arc', f: 'area', m: 'marker', e: 'eraser' };
  var HINTS = {
    pen: 'Pen: drag over the tile.',
    polyline: 'Polyline: click each corner; Enter or a double click finishes.',
    line: 'Line: click the two ends.',
    arc: 'Arc: click its start, a point on it, then its end.',
    area: 'Filled area: click each corner; Enter or a double click fills it.',
    marker: 'Marker: click beside the line, just before the intersection.',
    eraser: 'Eraser: click or drag over a shape to remove it.'
  };
  var WORD = { north: 'top', east: 'right', south: 'bottom', west: 'left' };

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
  function shapeD(s) {
    var p = s.points, d = 'M' + p[0][0] + ' ' + p[0][1];
    if (s.kind === 'area') {
      return d + p.slice(1).map(function (q) { return 'L' + q[0] + ' ' + q[1]; }).join('') + 'Z';
    }
    if (s.kind !== 'arc') {
      return d + p.slice(1).map(function (q) { return 'L' + q[0] + ' ' + q[1]; }).join('');
    }
    var g = arcGeom(p[0], p[1], p[2]);
    return d + 'A' + g.r + ' ' + g.r + ' 0 ' + (g.large ? 1 : 0) + ' ' + (g.clockwise ? 1 : 0) +
      ' ' + p[2][0] + ' ' + p[2][1];
  }
  function polyline(s) {
    if (s.kind !== 'arc') { return s.kind === 'area' ? s.points.concat([s.points[0]]) : s.points; }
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
  function inside(p, poly) {
    var odd = false;
    for (var i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      var a = poly[i], b = poly[j];
      if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]) { odd = !odd; }
    }
    return odd;
  }
  function hit(s, p) {
    if (s.kind === 'marker') {
      return Math.abs(p[0] - s.points[0][0]) <= MARKER / 2 + 2 && Math.abs(p[1] - s.points[0][1]) <= MARKER / 2 + 2;
    }
    if (s.kind === 'area' && inside(p, s.points)) { return true; }
    var line = polyline(s);
    for (var i = 1; i < line.length; i++) {
      if (segDist(p, line[i - 1], line[i]) <= Math.max(s.width, 2) / 2 + 2) { return true; }
    }
    return false;
  }
  // A marker heads for the middle of the tile from the nearest side (0 right, 90 down, 180 left, 270 up).
  function markerAngle(p) {
    var d = [p[0], p[1], SIZE - p[0], SIZE - p[1]], angles = [0, 90, 180, 270];
    return angles[d.indexOf(Math.min.apply(null, d))];
  }
  function edgePoint(e) { return e.side === 'north' ? [e.at, 0] : e.side === 'east' ? [SIZE, e.at] : e.side === 'south' ? [e.at, SIZE] : [0, e.at]; }

  function init(root) {
    var svg = root.querySelector('[data-canvas]');
    var form = root.closest('form');
    var field = form.querySelector('[name=shapes]');
    var roleField = form.querySelector('[name=role]');
    var widthInput = root.querySelector('[data-width]');
    var snapBox = root.querySelector('[data-snap]');
    var statusEl = root.querySelector('[data-status]');
    var joinsEl = root.querySelector('[data-joins]');
    var edgesEl = root.querySelector('[data-edges]');
    var problemsEl = root.querySelector('[data-problems]');
    var previewEl = root.querySelector('[data-preview]');
    var csrf = form.querySelector('[name=csrfmiddlewaretoken]');
    var tool = 'line', colour = BLACK, pending = [], cursor = [150, 150], edges = [];
    var shapes = [], past = [], future = [], erasing = false, recorded = false, dragging = false;
    var previewTimer = 0, previewSeq = 0;

    try { shapes = JSON.parse(field.value) || []; } catch (e) { shapes = []; }

    var defs = svgEl('defs', {}, svg);
    var pattern = svgEl('pattern', { id: 'tile-editor-grid', width: GRID, height: GRID, patternUnits: 'userSpaceOnUse' }, defs);
    svgEl('path', { d: 'M' + GRID + ' 0V' + GRID + 'H0', fill: 'none', stroke: '#e8e2dc', 'stroke-width': 0.5 }, pattern);
    svgEl('rect', { x: -PAD, y: -PAD, width: SIZE + 2 * PAD, height: SIZE + 2 * PAD, fill: '#f6f3ef', 'pointer-events': 'none' }, svg);
    svgEl('rect', { width: SIZE, height: SIZE, fill: '#fff', 'pointer-events': 'none' }, svg);
    var grid = svgEl('rect', { width: SIZE, height: SIZE, fill: 'url(#tile-editor-grid)', 'pointer-events': 'none' }, svg);
    var drawn = svgEl('g', { 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, svg);
    svgEl('rect', { width: SIZE, height: SIZE, fill: 'none', stroke: '#8b8178', 'stroke-width': 1, 'pointer-events': 'none' }, svg);
    var dotsG = svgEl('g', { 'pointer-events': 'none' }, svg);
    var overlay = svgEl('g', { 'pointer-events': 'none' }, svg);

    function say(text, isError) {
      statusEl.textContent = text;
      statusEl.classList.toggle('is-error', !!isError);
    }
    function snap(p) {
      var q = [clamp(p[0]), clamp(p[1])];
      if (snapBox.checked) { q = q.map(function (v) { return Math.round(v / GRID) * GRID; }); }
      return q.map(function (v) {
        return v < EDGE_MAGNET ? 0 : v > SIZE - EDGE_MAGNET ? SIZE : round2(v);
      });
    }
    function width() {
      var w = parseFloat(widthInput.value);
      return isNaN(w) ? 15 : Math.max(1, Math.min(60, w));
    }

    function renderShapes() {
      drawn.textContent = '';
      shapes.forEach(function (s) {
        if (s.kind === 'marker') {
          var p = s.points[0];
          var g = svgEl('g', { transform: 'translate(' + p[0] + ' ' + p[1] + ') rotate(' + s.angle + ')', 'data-shape': 'marker' }, drawn);
          svgEl('rect', { x: -MARKER / 2, y: -MARKER / 2, width: MARKER, height: MARKER, fill: GREEN }, g);
          svgEl('path', { d: 'M-6 0H6M2 -4L6 0L2 4', fill: 'none', stroke: '#fff', 'stroke-width': 1.5 }, g);
        } else if (s.kind === 'area') {
          svgEl('path', { d: shapeD(s), fill: s.colour, stroke: s.width ? s.colour : 'none', 'stroke-width': s.width, 'data-shape': 'area' }, drawn);
        } else {
          svgEl('path', { d: shapeD(s), fill: 'none', stroke: s.colour, 'stroke-width': s.width, 'data-shape': s.kind }, drawn);
        }
      });
    }
    function renderDots() {
      dotsG.textContent = '';
      [[0, 150], [150, 0], [300, 150], [150, 300]].forEach(function (m) {
        svgEl('circle', { cx: m[0], cy: m[1], r: 4, fill: 'none', stroke: '#b54213', 'stroke-width': 0.8, 'stroke-dasharray': '2 2' }, dotsG);
      });
      edges.forEach(function (e) {
        var p = edgePoint(e);
        var dot = svgEl('circle', { cx: p[0], cy: p[1], r: 5, fill: '#b54213', stroke: '#fff', 'stroke-width': 1.5, 'data-edge': e.side, 'data-at': e.at }, dotsG);
        svgEl('title', {}, dot).textContent = WORD[e.side] + ' edge, ' + e.at + ' mm';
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

    function showRead(data) {
      previewEl.innerHTML = data.svg;
      joinsEl.textContent = data.joins;
      edges = data.edges;
      edgesEl.textContent = edges.length ? edges.map(function (e) { return WORD[e.side] + ' ' + e.at + ' mm'; }).join(', ') : 'none';
      problemsEl.textContent = '';
      data.problems.forEach(function (text) {
        var li = document.createElement('li');
        li.textContent = text;
        problemsEl.appendChild(li);
      });
      renderDots();
    }
    function preview() {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(function () {
        var seq = ++previewSeq;
        fetch(root.dataset.previewUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf ? csrf.value : '' },
          body: JSON.stringify({ shapes: shapes, role: roleField.value })
        }).then(function (r) { return r.json().then(function (data) { return { ok: r.ok, data: data }; }); })
          .then(function (res) {
            if (seq !== previewSeq) { return; }
            if (res.ok) { showRead(res.data); } else { say(res.data.error, true); }
          });
      }, 100);
    }
    function changed() {
      field.value = JSON.stringify(shapes);
      renderShapes();
      renderOverlay();
      root.querySelector('[data-action=undo]').disabled = !past.length;
      root.querySelector('[data-action=redo]').disabled = !future.length;
      preview();
    }
    function record() {
      past.push(JSON.stringify(shapes));
      if (past.length > MAX_HISTORY) { past.shift(); }
      future = [];
    }
    function add(shape) {
      if (shapes.length >= MAX_SHAPES) { say('A design has at most ' + MAX_SHAPES + ' shapes.', true); return false; }
      record();
      shapes.push(shape);
      changed();
      return true;
    }

    function pressed(selector, test) {
      root.querySelectorAll(selector).forEach(function (b) {
        b.classList.toggle('is-active', test(b));
        b.setAttribute('aria-pressed', test(b) ? 'true' : 'false');
      });
    }
    function setTool(name) {
      tool = name;
      pending = [];
      pressed('[data-tool]', function (b) { return b.dataset.tool === name; });
      say(HINTS[name]);
      renderOverlay();
    }
    function setColour(hex) {
      colour = hex;
      pressed('[data-colour]', function (b) { return b.dataset.colour === hex; });
    }
    function setRole(name) {
      roleField.value = name;
      pressed('[data-role]', function (b) { return b.dataset.role === name; });
      preview();
    }

    function finish() {
      var area = tool === 'area';
      if (tool !== 'pen' && tool !== 'polyline' && !area) { return; }
      var need = area ? 3 : 2;
      if (pending.length < need) {
        if (pending.length) { say('A ' + (area ? 'filled area' : 'polyline') + ' needs at least ' + need + ' points.', true); }
        return;
      }
      add(area ? { kind: 'area', colour: colour, width: 0, points: pending }
               : { kind: tool, colour: colour, width: width(), points: pending });
      pending = [];
      say(HINTS[tool]);
      renderOverlay();
    }
    function erase(p) {
      for (var i = shapes.length - 1; i >= 0; i--) {
        if (hit(shapes[i], p)) {
          if (!recorded) { record(); recorded = true; }
          shapes.splice(i, 1);
          changed();
          return;
        }
      }
    }
    function place(p) {
      if (tool === 'eraser') { recorded = false; erase(p); return; }
      if (tool === 'marker') {
        if (shapes.filter(function (s) { return s.kind === 'marker'; }).length >= MAX_MARKERS) {
          say('A design has at most ' + MAX_MARKERS + ' markers.', true);
          return;
        }
        add({ kind: 'marker', colour: GREEN, points: [p], angle: markerAngle(p) });
        return;
      }
      if (pending.length && same(pending[pending.length - 1], p)) { return; }
      if (pending.length >= MAX_POINTS) { say('A shape has at most ' + MAX_POINTS + ' points.', true); return; }
      pending.push(p);
      if (tool === 'line' && pending.length === 2) {
        add({ kind: 'line', colour: colour, width: width(), points: pending });
        pending = [];
      } else if (tool === 'arc' && pending.length === 3) {
        if (!arcGeom(pending[0], pending[1], pending[2])) {
          say('The three points are in a straight line: pick a point off the line.', true);
          pending.pop();
        } else {
          add({ kind: 'arc', colour: colour, width: width(), points: pending });
          pending = [];
        }
      }
      renderOverlay();
    }

    function point(e) {
      var box = svg.getBoundingClientRect();
      var side = SIZE + 2 * PAD;
      return snap([(e.clientX - box.left) / box.width * side - PAD, (e.clientY - box.top) / box.height * side - PAD]);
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
    svg.addEventListener('dblclick', function () { if (tool === 'polyline' || tool === 'area') { finish(); } });

    snapBox.addEventListener('change', function () {
      grid.setAttribute('visibility', snapBox.checked ? 'visible' : 'hidden');
    });

    function transform(move, turn) {
      if (!shapes.length) { return; }
      record();
      shapes = shapes.map(function (s) {
        var out = { kind: s.kind, colour: s.colour, points: s.points.map(move).map(function (q) { return q.map(round2); }) };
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
        future.push(JSON.stringify(shapes));
        shapes = JSON.parse(past.pop());
        pending = [];
        changed();
      },
      redo: function () {
        if (!future.length) { return; }
        past.push(JSON.stringify(shapes));
        shapes = JSON.parse(future.pop());
        pending = [];
        changed();
      },
      clear: function () {
        if (!shapes.length) { return; }
        record();
        shapes = [];
        changed();
      }
    };
    root.querySelectorAll('[data-tool]').forEach(function (b) {
      b.addEventListener('click', function () { setTool(b.dataset.tool); });
    });
    root.querySelectorAll('[data-colour]').forEach(function (b) {
      b.addEventListener('click', function () { setColour(b.dataset.colour); });
    });
    root.querySelectorAll('[data-role]').forEach(function (b) {
      b.addEventListener('click', function () { setRole(b.dataset.role); });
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

    // A link's count is only asked for while its input is ticked in the Links list.
    form.querySelectorAll('[data-count-for]').forEach(function (box) {
      var tick = form.querySelector('input[name=link_inputs][value="' + box.dataset.countFor + '"]');
      if (!tick) { return; }
      var sync = function () { box.hidden = !tick.checked; };
      tick.addEventListener('change', sync);
      sync();
    });

    setColour(BLACK);
    setRole(roleField.value || 'normal');
    setTool('line');
    changed();
  }

  document.querySelectorAll('[data-tile-editor]').forEach(init);
})();
