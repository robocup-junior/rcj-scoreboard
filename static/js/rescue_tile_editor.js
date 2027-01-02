/* The Line tile editor's drawing area: a paint program on a 300 mm tile. The shapes are the stored
 * design ([{kind, colour, width, points}], see rescue/maps/tile_library/drawing.py), kept in the
 * form's hidden "shapes" field; the server reads the edge points, what joins and the problems off
 * them (connections.py) and the page shows them live: dots on the tile's border, a sentence, a list.
 *
 * Keyboard: a letter picks a tool, the arrow keys move a cross over the tile, Space places a point.
 */
(function () {
  'use strict';

  var SIZE = 300, PAD = 12, GRID = 10, MAX_GRID = 50, MARKER = 25, MIN_STEP = 2.5, EDGE_MAGNET = 4;
  var MAX_POINTS = 500, MAX_SHAPES = 500, MAX_MARKERS = 16, MAX_HISTORY = 200;
  var GREEN = '#00a551', BLACK = '#000000';
  var TOOLS = { c: 'select', p: 'pen', b: 'polyline', l: 'line', a: 'arc', f: 'area', m: 'marker', e: 'eraser' };
  var HINTS = {
    select: gettext('Select: click a line, or drag a box round several (Shift or Ctrl adds); then pick a colour or a width. Delete removes them, Escape lets go.'),
    pen: gettext('Pen: drag over the tile.'),
    polyline: gettext('Polyline: click each corner, the next segment follows the pointer; Enter or a double click finishes; right click or Backspace takes the last point back.'),
    line: gettext('Line: click the two ends.'),
    arc: gettext('Arc: click its start, a point on it, then its end; right click or Backspace takes the last point back.'),
    area: gettext('Filled area: click each corner; Enter or a double click fills it; right click or Backspace takes the last point back.'),
    marker: gettext('Marker: move next to a line and click: it snaps beside the line and lies along it, turned with the line.'),
    eraser: gettext('Eraser: click or drag over a shape to remove it.')
  };
  var WORD = {
    north: pgettext('tile edge', 'top'),
    east: pgettext('tile edge', 'right'),
    south: pgettext('tile edge', 'bottom'),
    west: pgettext('tile edge', 'left')
  };
  var EDGE_POINT = {
    north: gettext('top edge, %(at)s mm'),
    east: gettext('right edge, %(at)s mm'),
    south: gettext('bottom edge, %(at)s mm'),
    west: gettext('left edge, %(at)s mm')
  };

  var svgEl = window.rcj.svg;
  function round2(v) { return Math.round(v * 100) / 100; }
  function round1(v) { return Math.round(v * 10) / 10; }
  function clamp(v) { return Math.max(0, Math.min(SIZE, v)); }
  function same(a, b) { return a[0] === b[0] && a[1] === b[1]; }

  var arcGeom = window.RCJTileGeom.arcGeom, polyline = window.RCJTileGeom.polyline, shapeD = window.RCJTileGeom.shapeD;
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
  function hit(s, p, slack) {
    if (s.kind === 'marker') {
      // The pointer in the marker's own frame (the square turned by its angle).
      var turn = -s.angle * Math.PI / 180, dx = p[0] - s.points[0][0], dy = p[1] - s.points[0][1];
      var u = dx * Math.cos(turn) - dy * Math.sin(turn), v = dx * Math.sin(turn) + dy * Math.cos(turn);
      return Math.abs(u) <= MARKER / 2 + 2 && Math.abs(v) <= MARKER / 2 + 2;
    }
    if (s.kind === 'area' && inside(p, s.points)) { return true; }
    var line = polyline(s);
    for (var i = 1; i < line.length; i++) {
      if (segDist(p, line[i - 1], line[i]) <= Math.max(s.width, 2) / 2 + (slack || 2)) { return true; }
    }
    return false;
  }
  function edgePoint(e) { return e.side === 'north' ? [e.at, 0] : e.side === 'east' ? [SIZE, e.at] : e.side === 'south' ? [e.at, SIZE] : [0, e.at]; }

  function init(root) {
    var svg = root.querySelector('[data-canvas]');
    var form = root.closest('form');
    var field = form.querySelector('[name=shapes]');
    var roleField = form.querySelector('[name=role]');
    var widthInput = root.querySelector('[data-width]');
    var snapBox = root.querySelector('[data-snap]');
    var snapSizeInput = root.querySelector('[data-snap-size]');
    var statusEl = root.querySelector('[data-status]');
    var joinsEl = root.querySelector('[data-joins]');
    var edgesEl = root.querySelector('[data-edges]');
    var problemsEl = root.querySelector('[data-problems]');
    var previewEl = root.querySelector('[data-preview]');
    var csrf = form.querySelector('[name=csrfmiddlewaretoken]');
    var tool = 'line', colour = BLACK, pending = [], cursor = [150, 150], raw = [150, 150], edges = [];
    var ghostState = null, selected = [], band = null, styleKey = null;
    var appliesEl = root.querySelector('[data-applies]');
    var shapes = [], past = [], future = [], erasing = false, recorded = false, dragging = false;
    var previewTimer = 0, previewSeq = 0;

    try { shapes = JSON.parse(field.value) || []; } catch (e) { shapes = []; }

    var defs = svgEl('defs', {}, svg);
    var pattern = svgEl('pattern', { id: 'tile-editor-grid', width: GRID, height: GRID, patternUnits: 'userSpaceOnUse' }, defs);
    var gridLines = svgEl('path', { d: 'M' + GRID + ' 0V' + GRID + 'H0', fill: 'none', stroke: '#e8e2dc', 'stroke-width': 0.5 }, pattern);
    svgEl('rect', { x: -PAD, y: -PAD, width: SIZE + 2 * PAD, height: SIZE + 2 * PAD, fill: '#f6f3ef', 'pointer-events': 'none' }, svg);
    svgEl('rect', { width: SIZE, height: SIZE, fill: '#fff', 'pointer-events': 'none' }, svg);
    var grid = svgEl('rect', { width: SIZE, height: SIZE, fill: 'url(#tile-editor-grid)', 'pointer-events': 'none' }, svg);
    var drawn = svgEl('g', { 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, svg);
    svgEl('rect', { width: SIZE, height: SIZE, fill: 'none', stroke: '#8b8178', 'stroke-width': 1, 'pointer-events': 'none' }, svg);
    var dotsG = svgEl('g', { 'pointer-events': 'none' }, svg);
    var overlay = svgEl('g', { 'pointer-events': 'none' }, svg);
    var customColour = root.querySelector('[data-colour-custom]');

    function say(text, isError) {
      statusEl.textContent = text;
      statusEl.classList.toggle('is-error', !!isError);
    }
    // The snap size in mm (a whole number, 1 to MAX_GRID; 10 until the user sets another). It is kept in
    // this browser, not in the design: it is how this person likes to draw.
    var SNAP_KEY = 'rcj-tile-editor-snap-size';
    function gridSize() {
      var n = parseFloat(snapSizeInput.value);
      return isNaN(n) ? GRID : Math.max(1, Math.min(MAX_GRID, Math.round(n)));
    }
    function drawGrid() {
      var n = gridSize();
      pattern.setAttribute('width', n);
      pattern.setAttribute('height', n);
      gridLines.setAttribute('d', 'M' + n + ' 0V' + n + 'H0');
    }
    try { var kept = window.localStorage.getItem(SNAP_KEY); if (kept) { snapSizeInput.value = kept; } } catch (e) { /* storage blocked: the default stays */ }
    function snap(p) {
      var q = [clamp(p[0]), clamp(p[1])];
      if (snapBox.checked) { q = window.RCJTileGeom.snapToGrid(q, gridSize()); }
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
        svgEl('title', {}, dot).textContent = interpolate(EDGE_POINT[e.side], { at: e.at }, true);
      });
    }
    function renderGhost() {
      var spot = window.RCJTileGeom.snapMarker(shapes, raw);
      var state = spot ? 'snapped' : 'none';
      var at = spot ? spot.point : raw;
      var g = svgEl('g', { transform: 'translate(' + at[0] + ' ' + at[1] + ') rotate(' + (spot ? spot.angle : 0) + ')',
        'data-ghost': state, opacity: spot ? 0.6 : 0.5 }, overlay);
      svgEl('rect', { x: -MARKER / 2, y: -MARKER / 2, width: MARKER, height: MARKER, fill: spot ? GREEN : '#9ca3af' }, g);
      if (state !== ghostState) {
        ghostState = state;
        say(spot ? HINTS.marker : gettext('Move next to a line.'));
      }
    }
    // The shape being drawn as it will look: the points so far plus the pointer, in the chosen colour and
    // width (half see-through). An arc with two points placed already curves through the pointer.
    function renderPending() {
      var pts = pending.concat([cursor]);
      var look = { fill: 'none', stroke: colour, 'stroke-width': width(), 'stroke-opacity': 0.55, 'data-preview-shape': tool };
      if (tool === 'area') {
        if (pts.length >= 3) {
          svgEl('path', { d: shapeD({ kind: 'area', points: pts }), fill: colour, 'fill-opacity': 0.4, stroke: 'none', 'data-preview-shape': 'area' }, overlay);
        } else {
          svgEl('path', { d: shapeD({ kind: 'polyline', points: pts }), fill: 'none', stroke: colour, 'stroke-width': 2, 'stroke-opacity': 0.55, 'data-preview-shape': 'area' }, overlay);
        }
      } else if (tool === 'arc' && pts.length === 3 && arcGeom(pts[0], pts[1], pts[2])) {
        svgEl('path', Object.assign({ d: shapeD({ kind: 'arc', points: pts }) }, look), overlay);
      } else {
        svgEl('path', Object.assign({ d: shapeD({ kind: 'polyline', points: pts }) }, look), overlay);
      }
      pending.forEach(function (p) { svgEl('circle', { cx: p[0], cy: p[1], r: 3, fill: '#b54213' }, overlay); });
    }
    function renderOverlay() {
      overlay.textContent = '';
      if (tool === 'marker') { renderGhost(); return; }
      selected.forEach(function (i) {
        if (!shapes[i]) { return; }
        svgEl('path', { d: shapeD(shapes[i]), fill: 'none', stroke: '#2563eb', 'stroke-opacity': 0.45,
          'stroke-width': Math.max(shapes[i].width || 0, 2) + 5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
          'data-selected': i }, overlay);
      });
      if (tool === 'select') {
        if (band) {
          svgEl('rect', { x: Math.min(band.from[0], band.to[0]), y: Math.min(band.from[1], band.to[1]),
            width: Math.abs(band.to[0] - band.from[0]), height: Math.abs(band.to[1] - band.from[1]),
            fill: '#2563eb', 'fill-opacity': 0.08, stroke: '#2563eb', 'stroke-dasharray': '4 3' }, overlay);
        }
        return;
      }
      if (pending.length) { renderPending(); }
      svgEl('path', { d: 'M' + (cursor[0] - 6) + ' ' + cursor[1] + 'H' + (cursor[0] + 6) + 'M' + cursor[0] + ' ' +
        (cursor[1] - 6) + 'V' + (cursor[1] + 6), stroke: '#b54213', 'stroke-width': 1 }, overlay);
    }

    function showRead(data) {
      previewEl.innerHTML = data.svg;
      joinsEl.textContent = data.joins;
      edges = data.edges;
      edgesEl.textContent = edges.length ? edges.map(function (e) { return WORD[e.side] + ' ' + e.at + ' mm'; }).join(', ') : gettext('none'); // not translated: mm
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
      styleKey = null;
      past.push(JSON.stringify(shapes));
      if (past.length > MAX_HISTORY) { past.shift(); }
      future = [];
    }
    function add(shape) {
      if (shapes.length >= MAX_SHAPES) { say(interpolate(gettext('A design has at most %(limit)s shapes.'), { limit: MAX_SHAPES }, true), true); return false; }
      record();
      shapes.push(shape);
      changed();
      return true;
    }

    // The selected shapes are indices into shapes; anything that reorders or replaces shapes lets go.
    function setSelection(list) {
      selected = list;
      styleKey = null;
      var lines = selected.filter(function (i) { return shapes[i].kind !== 'area'; });
      appliesEl.textContent = selected.length
        ? interpolate(ngettext('Selected: %(count)s shape', 'Selected: %(count)s shapes', selected.length), { count: selected.length }, true)
        : gettext('New lines');
      if (selected.length) {
        var first = shapes[lines.length ? lines[0] : selected[0]];
        setColour(first.colour);
        if (lines.length) { widthInput.value = first.width; }
      }
      renderOverlay();
    }
    // One undo step per run of colour or width changes on the same selection (a colour picker fires many).
    function restyle(key, change) {
      if (!selected.length) { return; }
      if (styleKey !== key) { record(); }
      styleKey = key;
      selected.forEach(function (i) { change(shapes[i]); });
      field.value = JSON.stringify(shapes);
      renderShapes();
      renderOverlay();
      root.querySelector('[data-action=undo]').disabled = !past.length;
      root.querySelector('[data-action=redo]').disabled = !future.length;
      preview();
    }
    function pickColour(hex) {
      setColour(hex);
      restyle('colour', function (s) { if (s.kind !== 'marker') { s.colour = hex; } });
    }
    function pickWidth() {
      var w = width();
      restyle('width', function (s) { if (s.kind !== 'marker' && s.kind !== 'area') { s.width = w; } });
    }
    function pick(p) {
      for (var i = shapes.length - 1; i >= 0; i--) {
        if (shapes[i].kind !== 'marker' && hit(shapes[i], p, 3)) { return i; }
      }
      return -1;
    }
    function inBox(p, b) { return p[0] >= b[0] && p[0] <= b[2] && p[1] >= b[1] && p[1] <= b[3]; }
    function touches(s, b) {
      var line = polyline(s);
      for (var i = 0; i < line.length; i++) {
        var a = line[i], c = line[i + 1] || a, n = Math.ceil(Math.hypot(c[0] - a[0], c[1] - a[1]) / 2.5) || 1;
        for (var k = 0; k <= n; k++) {
          if (inBox([a[0] + (c[0] - a[0]) * k / n, a[1] + (c[1] - a[1]) * k / n], b)) { return true; }
        }
      }
      return false;
    }
    function endSelect() {
      var b = band, add = b.add;
      band = null;
      var box = [Math.min(b.from[0], b.to[0]), Math.min(b.from[1], b.to[1]), Math.max(b.from[0], b.to[0]), Math.max(b.from[1], b.to[1])];
      var found = [];
      if (Math.hypot(b.to[0] - b.from[0], b.to[1] - b.from[1]) < 3) {
        var i = pick(b.from);
        if (i >= 0) { found = [i]; }
      } else {
        shapes.forEach(function (s, i) { if (s.kind !== 'marker' && touches(s, box)) { found.push(i); } });
      }
      if (!add) { setSelection(found); return; }
      var now = selected.slice();
      found.forEach(function (i) {
        var at = now.indexOf(i);
        if (at < 0) { now.push(i); } else if (found.length === 1) { now.splice(at, 1); }
      });
      setSelection(now);
    }
    function removeSelected() {
      if (!selected.length) { return; }
      record();
      shapes = shapes.filter(function (s, i) { return selected.indexOf(i) < 0; });
      selected = [];
      setSelection([]);
      changed();
    }

    function pressed(selector, test) {
      root.querySelectorAll(selector).forEach(function (b) {
        b.classList.toggle('is-active', test(b));
        b.setAttribute('aria-pressed', test(b) ? 'true' : 'false');
      });
    }
    function setTool(name) {
      tool = name;
      ghostState = null;
      pending = [];
      band = null;
      if (selected.length) { setSelection([]); }
      pressed('[data-tool]', function (b) { return b.dataset.tool === name; });
      say(HINTS[name]);
      renderOverlay();
    }
    function setColour(hex) {
      colour = hex;
      pressed('[data-colour]', function (b) { return b.dataset.colour === hex; });
      var named = !!root.querySelector('[data-colour="' + hex + '"]');
      customColour.parentNode.classList.toggle('is-active', !named);
      if (!named) { customColour.value = hex; }
    }
    function setRole(name) {
      roleField.value = name;
      pressed('[data-role]', function (b) { return b.dataset.role === name; });
      preview();
    }

    // The point placed last of the line, arc or area being drawn (right click, Backspace). False when
    // nothing is being drawn, so the key or the click keeps its usual meaning.
    function takeBack() {
      if (!pending.length || dragging || tool === 'pen' || tool === 'select' || tool === 'eraser' || tool === 'marker') { return false; }
      pending.pop();
      say(HINTS[tool]);
      renderOverlay();
      return true;
    }
    function finish() {
      var area = tool === 'area';
      if (tool !== 'pen' && tool !== 'polyline' && !area) { return; }
      var need = area ? 3 : 2;
      if (pending.length < need) {
        if (pending.length) {
          say(area ? gettext('A filled area needs at least 3 points.') : gettext('A polyline needs at least 2 points.'), true);
        }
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
          selected = [];
          changed();
          return;
        }
      }
    }
    function place(p) {
      if (tool === 'select') { return; }
      if (tool === 'eraser') { recorded = false; erase(p); return; }
      if (tool === 'marker') {
        if (shapes.filter(function (s) { return s.kind === 'marker'; }).length >= MAX_MARKERS) {
          say(interpolate(gettext('A design has at most %(limit)s markers.'), { limit: MAX_MARKERS }, true), true);
          return;
        }
        var spot = window.RCJTileGeom.snapMarker(shapes, raw);
        if (!spot) { say(gettext('Move next to a line.'), true); return; }
        add({ kind: 'marker', colour: GREEN, points: [spot.point], angle: spot.angle });
        return;
      }
      if (pending.length && same(pending[pending.length - 1], p)) { return; }
      if (pending.length >= MAX_POINTS) { say(interpolate(gettext('A shape has at most %(limit)s points.'), { limit: MAX_POINTS }, true), true); return; }
      pending.push(p);
      if (tool === 'line' && pending.length === 2) {
        add({ kind: 'line', colour: colour, width: width(), points: pending });
        pending = [];
      } else if (tool === 'arc' && pending.length === 3) {
        if (!arcGeom(pending[0], pending[1], pending[2])) {
          say(gettext('The three points are in a straight line: pick a point off the line.'), true);
          pending.pop();
        } else {
          add({ kind: 'arc', colour: colour, width: width(), points: pending });
          pending = [];
        }
      }
      renderOverlay();
    }

    // The pointer on the tile in mm, not snapped: a marker snaps to a line, not to the grid.
    function pointer(e) {
      var box = svg.getBoundingClientRect();
      var side = SIZE + 2 * PAD;
      return [clamp((e.clientX - box.left) / box.width * side - PAD), clamp((e.clientY - box.top) / box.height * side - PAD)];
    }
    svg.addEventListener('pointerdown', function (e) {
      if (e.button) { return; }
      svg.focus({ preventScroll: true });
      svg.setPointerCapture(e.pointerId);
      raw = pointer(e);
      cursor = snap(raw);
      if (tool === 'select') { band = { from: raw, to: raw, add: e.shiftKey || e.ctrlKey || e.metaKey }; return; }
      if (tool === 'pen') { pending = []; dragging = true; }
      if (tool === 'eraser') { erasing = true; recorded = false; erase(cursor); return; }
      place(cursor);
    });
    svg.addEventListener('pointermove', function (e) {
      raw = pointer(e);
      cursor = snap(raw);
      if (band) { band.to = raw; }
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
      if (band) { endSelect(); }
      if (dragging) { dragging = false; finish(); }
    });
    svg.addEventListener('contextmenu', function (e) { if (takeBack()) { e.preventDefault(); } });
    svg.addEventListener('dblclick', function () { if (tool === 'polyline' || tool === 'area') { finish(); } });

    function showGrid() { grid.setAttribute('visibility', snapBox.checked ? 'visible' : 'hidden'); }
    snapBox.addEventListener('change', showGrid);
    snapSizeInput.addEventListener('input', function () {
      drawGrid();
      try { window.localStorage.setItem(SNAP_KEY, String(gridSize())); } catch (e) { /* storage blocked */ }
    });
    snapSizeInput.addEventListener('change', function () { snapSizeInput.value = gridSize(); });

    function transform(move, turn) {
      if (!shapes.length) { return; }
      record();
      shapes = shapes.map(function (s) {
        var out = { kind: s.kind, colour: s.colour, points: s.points.map(move).map(function (q) { return q.map(round2); }) };
        if (s.kind === 'marker') { out.angle = round1(turn(s.angle)); } else { out.width = s.width; }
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
        setSelection([]);
        changed();
      },
      redo: function () {
        if (!future.length) { return; }
        past.push(JSON.stringify(shapes));
        shapes = JSON.parse(future.pop());
        pending = [];
        setSelection([]);
        changed();
      },
      clear: function () {
        if (!shapes.length) { return; }
        record();
        shapes = [];
        setSelection([]);
        changed();
      }
    };
    root.querySelectorAll('[data-tool]').forEach(function (b) {
      b.addEventListener('click', function () { setTool(b.dataset.tool); });
    });
    root.querySelectorAll('[data-colour]').forEach(function (b) {
      b.addEventListener('click', function () { pickColour(b.dataset.colour); });
    });
    customColour.addEventListener('input', function () { pickColour(customColour.value.toLowerCase()); });
    widthInput.addEventListener('input', pickWidth);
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
        var step = (e.shiftKey ? 5 : 1) * gridSize();
        cursor = [clamp(cursor[0] + ARROWS[e.key][0] * step), clamp(cursor[1] + ARROWS[e.key][1] * step)];
        raw = cursor;
        renderOverlay();
      } else if (e.target === svg && e.key === ' ') {
        place(snap(cursor));
      } else if (e.target === svg && e.key === 'Enter') {
        finish();
      } else if (e.key === 'Backspace' && takeBack()) {
        // one point back, like a right click
      } else if ((e.key === 'Delete' || e.key === 'Backspace') && selected.length) {
        removeSelected();
      } else if (e.key === 'Escape') {
        if (selected.length) { setSelection([]); }
        band = null;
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

    drawGrid();
    showGrid();
    setColour(BLACK);
    setRole(roleField.value || 'normal');
    setTool('line');
    changed();
  }

  document.querySelectorAll('[data-tile-editor]').forEach(init);
})();

/* The Links list of a tile's edit page: a link's count box shows only while its input is picked.
 * The server renders the boxes of unpicked links hidden; this adds and removes them as the pick
 * list changes (its rows are checkboxes named link_inputs). */
(function () {
  document.querySelectorAll('form').forEach(function (form) {
    var boxes = form.querySelectorAll('[data-count-for]');
    if (!boxes.length) { return; }
    form.addEventListener('change', function (e) {
      var tick = e.target;
      if (!tick || tick.name !== 'link_inputs') { return; }
      boxes.forEach(function (box) {
        if (box.dataset.countFor === tick.value) { box.hidden = !tick.checked; }
      });
    });
  });
})();
