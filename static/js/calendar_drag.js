/* The tournament calendar, part 3 of 4 (see calendar_core.js): drag and drop of matches, runs,
 * items and round blocks, drawing a new item, the open and closed times (Hours mode, Fields &
 * rooms), Select area, and the shift with its preview on the grid.
 */
(() => {
  'use strict';
  const C = window.RCJCalendarParts;
  if (!C) return; // no calendar on this page
  const {
    root, $, $$, STAGE, PXM_BASE, CSRF, S, hhmm, clamp, h, realMatches, mkey, plusDays, matchState, itemState,
    selLeague, gridFor, snap, moveGrid, toast, showLatest, ask, post, write, reload, shownDays, Y, sliceTables, host,
    renderGrid, selection, refreshSel,
  } = C;

  /* ---- drag and drop ---- */
  function startDrag(e, d, el) {
    if (S.area || S.paint) { e.preventDefault(); return; }
    S.drag = d; d.el = el; d.marks = null; d.idx = null;
    e.dataTransfer.setData('text/plain', d.key);
    e.dataTransfer.effectAllowed = 'move';
    setTimeout(() => { el.classList.add('src'); }, 0);
    if (d.kind === 'match') d.multi = dragSelection(d);
    if (d.kind === 'match' && d.obj.day && !d.multi) { const tray = $('[data-tray]'); if (tray) tray.hidden = false; } // a drop zone to unplace
    // A run has no marks endpoint: its move is checked at the drop (amber asks, red refuses).
    if (d.kind !== 'block' && !d.multi && d.obj.kind !== 'run') loadMarks(d);
    if (d.multi) { d.levels = {}; previewShift(d, 0); }
  }
  /* Dragging one of several selected matches moves the whole selection (CAL-11 b): the matches of
     one stage that are placed and may be moved; the others in the selection stay where they are. */
  function dragSelection(d) {
    if (!S.sel.has(d.key)) return null;
    const kind = d.obj.kind; // matches move with matches (one stage), runs with runs
    const ms = selection().filter((s) => s.kind === kind).map((s) => s.item);
    if (ms.length < 2 || !ms.includes(d.obj) || ms.some((m) => !m.edit || m.day == null || m.table == null)) return null;
    if (kind === 'match' && new Set(ms.map((m) => m.stage)).size !== 1) return null;
    return ms;
  }
  let previewTimer = null;
  function previewShift(d, delta) { // the ripple as the drag preview: each moved match marked by what it would collide with
    clearTimeout(previewTimer);
    if (!delta) { d.levels = {}; return; }
    previewTimer = setTimeout(async () => {
      const rows = d.multi.map((m) => ({ id: m.id, version: m.version }));
      const r = await post(C.D.urls.shift, Object.assign(d.obj.kind === 'run' ? { kind: 'run', runs: rows } : { matches: rows }, { minutes: delta, preview: true }));
      if (S.drag === d && r.status === 200 && r.json.levels) { d.levels = r.json.levels; d.levelsFor = delta; if (d.last) showGhost(target(d.last.e, d.last.body), d.last.body); }
    }, 120);
  }
  function endDrag() { S.drag = null; C.renderTray(); clearGhost(); $$('.cal2-mark').forEach((x) => x.remove()); $$('.src').forEach((x) => x.classList.remove('src')); }
  let ghost = null;
  const clearGhost = () => { if (ghost) { ghost.remove(); ghost = null; } };
  async function loadMarks(d) {
    const p = new URLSearchParams({ kind: d.kind === 'event' ? 'event' : 'match', id: d.obj.id, days: shownDays().map((x) => x.date).join(','), from: C.D.from, to: C.D.to });
    try {
      const r = await fetch(C.D.urls.marks + '?' + p, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (!r.ok) return;
      const j = await r.json();
      if (S.drag !== d) return;
      d.marks = j; d.idx = new Map();
      for (const m of j.marks) d.idx.set(d.kind === 'event' ? m.day + '|' + m.start : m.table + '|' + m.day + '|' + m.start, m);
      paintMarks(d);
      if (d.last && ghost) { const t = target(d.last.e, d.last.body); if (t) showGhost(t, d.last.body); }
    } catch (e) { /* the server still checks at the drop */ }
  }
  function paintMarks(d) {
    if (!d.marks) return;
    for (const body of $$('.cal2-dbody')) {
      const day = body.dataset.day;
      if (d.kind === 'event') {
        const ms = d.marks.marks.filter((m) => m.day === day).sort((a, b) => a.start - b.start);
        let run = null;
        const flush = () => { if (run) { body.append(h('div', { class: 'cal2-mark amber', style: 'left:' + d.el.offsetLeft + 'px;width:' + d.el.offsetWidth + 'px;top:' + Y(run.s) + 'px;height:' + (run.e - run.s) * C.PXM + 'px' })); run = null; } };
        for (const m of ms) {
          const end = m.start + (d.dur || 5);
          if (run && m.start <= run.e) run.e = Math.max(run.e, end); else { flush(); run = { s: m.start, e: end }; }
        }
        flush();
        continue;
      }
      const step = d.marks.step;
      for (const c of C.G.cols) {
        if (c.col) continue;
        const ms = d.marks.marks.filter((m) => String(m.table) === String(c.id) && m.day === day).sort((a, b) => a.start - b.start);
        let run = null;
        const flush = () => { if (run) { body.append(h('div', { class: 'cal2-mark ' + run.l, style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(run.s) + 'px;height:' + (run.e - run.s) * C.PXM + 'px' })); run = null; } };
        for (const m of ms) {
          if (run && run.l === m.level && m.start <= run.e) run.e = m.start + step; else { flush(); run = { l: m.level, s: m.start, e: m.start + step }; }
        }
        flush();
      }
    }
  }
  function target(e, body) {
    const d = S.drag;
    if (!d || S.view !== 'calendar') return null;
    const r = body.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const day = body.dataset.day;
    if (d.kind === 'block') {
      const league = C.LG[d.obj.league];
      const step = Math.max(5, league ? league.slot : 15);
      const delta = Math.round((e.clientY - d.startY) / C.PXM / step) * step;
      return { day, delta, start: d.top + delta, end: d.top + delta + d.dur };
    }
    if (d.kind === 'event') {
      const g = gridFor(selLeague(), day);
      const start = clamp(snap(C.D.from + (y - d.grab) / C.PXM, g), C.D.from, C.D.to - d.dur);
      // From a location's column, the column under the pointer is where it goes (any location).
      const col = d.from != null ? C.G.cols.find((c) => !c.col && x >= c.x && x < c.x + c.w) : null;
      return { day, start, end: start + d.dur, col };
    }
    if (d.multi) { // time only: the whole selection keeps its tables
      const m = d.obj, g = moveGrid(m, day);
      const start = clamp(snap(C.D.from + (y - (d.grab || 0)) / C.PXM, g), C.D.from, C.D.to - m.dur);
      // Days apart by the calendar, not by position: a day outside the tournament dates may sit between.
      const delta = Math.round((Date.parse(day) - Date.parse(m.day)) / 86400000) * 1440 + start - m.start;
      const col = C.G.cols.find((c) => x >= c.x && x < c.x + c.w);
      return { day, start, end: start + m.dur, multi: true, delta, col: col && !col.col ? col : null };
    }
    const col = C.G.cols.find((c) => x >= c.x && x < c.x + c.w);
    if (!col || col.col) return null;
    const m = d.obj, g = moveGrid(m, day);
    const raw = C.D.from + (y - (d.grab || 0)) / C.PXM;
    const start = clamp(snap(raw, g), C.D.from, C.D.to - m.dur);
    // A match goes on a soccer field, a run on a rescue field: any other column refuses.
    const table = C.TBL[col.id], own = table.group === (m.kind === 'run' ? 'rescue' : 'soccer');
    const takes = own && (!table.leagues.length || table.leagues.includes(m.league));
    const mark = d.idx ? d.idx.get(col.id + '|' + day + '|' + start) : null;
    return { day, col, start, end: start + m.dur, mark, takes, own };
  }
  /* The placed match under the pointer: dropping on it means "swap with it", whatever the grid
   * snapping says (a slightly off drop must not turn into a clash with the match it covers). */
  function matchUnder(e, d) {
    if (d.kind !== 'match' || d.obj.kind === 'run') return null; // runs never swap
    const el = document.elementFromPoint(e.clientX, e.clientY);
    const hit = el && el.closest ? el.closest('.cal2-m[data-key^="match:"]') : null;
    const other = hit && C.MATCH[hit.dataset.key];
    return other && other.id !== d.obj.id && other.table != null ? other : null;
  }
  function onOver(e, body) {
    const t = target(e, body);
    if (!t) { clearGhost(); return; }
    e.preventDefault(); e.dataTransfer.dropEffect = 'move';
    S.drag.last = { e: { clientX: e.clientX, clientY: e.clientY }, body };
    if (S.drag.multi) { if (S.drag.levelsFor !== t.delta) previewShift(S.drag, t.delta); showGhost(t, body); return; }
    t.over = matchUnder(e, S.drag);
    showGhost(t, body);
  }
  function showGhost(t, body) {
    if (!ghost || ghost.parentNode !== body) { clearGhost(); ghost = h('div', { class: 'cal2-ghost' }); body.append(ghost); }
    const d = S.drag;
    let cls = 'ok', text = hhmm(t.start);
    if (d.multi) {
      ghost.className = 'cal2-ghost cal2-ghost-group';
      ghost.style.cssText = 'left:0;top:0;width:0;height:0';
      ghost.replaceChildren(...d.multi.filter((m) => m.day === t.day || (t.delta && m.day)).map((m) => {
        const c = C.G.cols.find((x) => x.id === m.table);
        if (!c || c.col) return null;
        const lv = (d.levels || {})[m.id] || 'ok', s = m.start + t.delta;
        return h('div', { class: 'cal2-ghost ' + (lv === 'red' ? 'bad' : lv === 'amber' ? 'warn' : 'ok') + ' cal2-ghost-one',
          style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(s) + 'px;height:' + m.dur * C.PXM + 'px' }, hhmm(s));
      }).filter(Boolean));
      return;
    }
    if (d.kind === 'block') {
      ghost.className = 'cal2-ghost ok';
      ghost.style.cssText = 'left:' + (d.el.offsetLeft) + 'px;width:' + d.el.offsetWidth + 'px;top:' + Y(t.start) + 'px;height:' + d.dur * C.PXM + 'px';
      ghost.textContent = (t.delta >= 0 ? '+' : '') + t.delta + ' min: ' + hhmm(t.start);
      return;
    }
    if (d.kind === 'event') {
      const hit = d.idx && d.idx.get(t.day + '|' + t.start);
      if (hit) { cls = 'warn'; text += ' ' + hit.reasons[0]; }
      const gx = t.col ? t.col.x + 1 : d.el.offsetLeft, gw = t.col ? t.col.w - 2 : d.el.offsetWidth;
      if (t.col && t.col.id !== d.from) text += ' ' + C.TBL[t.col.id].name;
      ghost.style.cssText = 'left:' + gx + 'px;width:' + gw + 'px;top:' + Y(t.start) + 'px;height:' + d.dur * C.PXM + 'px';
    } else if (t.over) {
      const o = t.over, oc = C.G.cols.find((c) => c.id === o.table);
      cls = 'swap'; text = 'Swap with ' + o.code + ' (' + hhmm(o.start) + ' ' + C.TBL[o.table].name + ')';
      ghost.style.cssText = 'left:' + oc.x + 'px;width:' + oc.w + 'px;top:' + Y(o.start) + 'px;height:' + o.dur * C.PXM + 'px;pointer-events:none';
    } else {
      const mk = t.mark;
      if (mk && t.own) {
        cls = mk.level === 'red' ? 'bad' : mk.level === 'swap' ? 'swap' : 'warn';
        text += ' ' + C.TBL[t.col.id].name + ' ' + (mk.level === 'red' ? 'NEEDS CONFIRMATION: ' : mk.level === 'swap' ? '' : 'WARN: ') + mk.reasons[0] + (mk.reasons.length > 1 ? ' (+' + (mk.reasons.length - 1) + ')' : '');
      } else if (t.takes === false) { cls = 'bad'; text += ' ' + C.TBL[t.col.id].name + (d.obj.kind === 'run' || !t.own ? ' REFUSED: not a field of this league' : ' NEEDS CONFIRMATION: does not serve this league'); }
      else text += ' ' + C.TBL[t.col.id].name + (d.marks ? ' OK' : d.obj.kind === 'run' ? '' : ' (checking...)');
      ghost.style.cssText = 'left:' + t.col.x + 'px;width:' + t.col.w + 'px;top:' + Y(t.start) + 'px;height:' + d.obj.dur * C.PXM + 'px';
    }
    ghost.className = 'cal2-ghost ' + cls;
    ghost.textContent = text;
  }
  async function onDrop(e, body) {
    const t = target(e, body), d = S.drag;
    e.preventDefault();
    clearGhost();
    if (!t || !d) return;
    const when = t.day + 'T' + hhmm(t.start);
    if (d.multi) {
      const anchor = d.obj.table; // dropped on another table's column: move them there, keeping their times
      if (d.obj.kind !== 'run' && t.col && anchor != null && t.col.id !== anchor) { await moveMatches({ matches: d.multi.map((m) => m.id), target: t.col.id }, null); return; }
      // A drop of matches previews the ripple first, like the Shift dialog: nothing moves before Apply.
      if (t.delta) { if (d.obj.kind === 'run') await shiftSelection(d.multi, t.delta); else previewShiftOnGrid(d.multi, t.delta); }
      return;
    }
    if (d.kind === 'event') {
      const moved = t.col && t.col.id !== d.from;
      if (!moved && d.obj.segments[0].day === t.day && d.obj.segments[0].start === t.start) return;
      await write(C.D.urls.eventMove, Object.assign({ event: d.obj.id, token: d.obj.token, start: when }, moved ? { from: d.from, table: t.col.id } : {}));
    } else if (d.kind === 'block') {
      if (!t.delta) return;
      await moveRound(d.obj, t.delta);
    } else {
      const m = d.obj;
      if (m.day === t.day && m.start === t.start && m.table === t.col.id) return;
      if (m.kind === 'run') { await write(C.D.urls.move, { kind: 'run', id: m.id, version: m.version, start: when, table: t.col.id }); return; }
      const faded = matchState(m) === 'grey';
      const covered = matchUnder(e, d);
      const swapId = covered ? covered.id : t.mark && t.mark.level === 'swap' && t.mark.swap;
      if (swapId) {
        const other = C.MATCH['match:' + swapId];
        if (!other) { toast('The match in that slot is gone. The calendar was reloaded.', 'bad'); await reload(); return; }
        if (!other.edit) { toast('You may not move ' + other.code + ', so you cannot swap with it. Nothing was changed.', 'bad'); return; }
        await write(C.D.urls.swap, { a: m.id, b: other.id, versions: { a: m.version, b: other.version }, faded: faded || matchState(other) === 'grey' });
      } else {
        await write(C.D.urls.move, { match: m.id, version: m.version, start: when, table: t.col.id, faded, stage: STAGE });
      }
    }
  }

  /* ---- drawing a new event in the Events lane; selecting an area ---- */
  function startDraw(e, body, day) {
    if (e.button !== 0 || !C.D.canAdd || C.D.archived || S.view !== 'calendar') return;
    const r = body.getBoundingClientRect();
    if (e.target.closest('.cal2-ev, .cal2-m, .cal2-gb, .cal2-prop, .cal2-band, .cal2-bandlbl, .cal2-blk')) return;
    const px = e.clientX - r.left;
    // CAL-A b: a drag on a location's column draws an item held there (people and teams are no locations)
    const col = px >= C.LW && C.G && C.D.by === 'location' ? C.G.cols.find((c) => !c.col && px >= c.x && px < c.x + c.w) : null;
    if (px >= C.LW && !col) return;
    e.preventDefault();
    const rowAt = (cy) => C.D.from + Math.round((cy - r.top) / C.PXM);
    const a0 = rowAt(e.clientY); let a1 = a0;
    const band = h('div', { class: 'cal2-drawsel', style: col ? 'left:' + col.x + 'px;width:' + col.w + 'px' : 'width:' + (C.LW - 4) + 'px' }); body.append(band);
    const upd = () => { const s = Math.min(a0, a1), z = Math.max(a0, a1); band.style.top = Y(s) + 'px'; band.style.height = Math.max(6, (z - s) * C.PXM) + 'px'; };
    upd();
    const mm = (x) => { a1 = clamp(rowAt(x.clientY), C.D.from, C.D.to); upd(); };
    const mu = () => {
      removeEventListener('mousemove', mm); removeEventListener('mouseup', mu); band.remove();
      let s = clamp(Math.min(a0, a1), C.D.from, C.D.to - 5), z = Math.max(a0, a1);
      if (z - s < 5) z = s + 60;
      const league = selLeague();
      if (league) { // snap to the selected league's slot grid; the form still takes any time
        const g = gridFor(league, day.date);
        s = Math.max(C.D.from, Math.floor((s - g.anchor) / g.step) * g.step + g.anchor);
        z = Math.max(s + g.step, Math.ceil((z - g.anchor) / g.step) * g.step + g.anchor);
      }
      const p = new URLSearchParams({ date: day.date, start: hhmm(s), end: hhmm(Math.min(z, 1439)), next: location.pathname + location.search });
      if (league) p.append('leagues', league.id);
      if (col) p.append('tables', col.id); // exactly that table, nothing spans several
      location.href = C.D.urls.eventNew + '?' + p;
    };
    addEventListener('mousemove', mm); addEventListener('mouseup', mu);
  }
  /* ---- Hours mode (W-11, P-C5): drag over one or more table columns to open or close them.
     Nothing is asked: the hours are written at once and the toast offers Undo. ---- */
  function startPaint(e, body, day, cols) {
    if (e.button !== 0 || S.view !== 'calendar') return;
    const r = body.getBoundingClientRect(), x0 = e.clientX - r.left;
    const live = cols.filter((c) => !c.col);
    const colAt = (x) => live.find((c) => x >= c.x && x < c.x + c.w);
    const first = colAt(x0);
    if (!first) return;
    e.preventDefault();
    const step = S.zoom ? 5 : 15;
    const rowAt = (cy) => Math.round((C.D.from + (cy - r.top) / C.PXM) / step) * step;
    const a0 = clamp(rowAt(e.clientY), C.D.from, C.D.to); let a1 = a0, last = first;
    const band = h('div', { class: 'cal2-drawsel' }); body.append(band);
    const span = () => { const i = live.indexOf(first), j = live.indexOf(last); return live.slice(Math.min(i, j), Math.max(i, j) + 1); };
    const upd = () => {
      const s = Math.min(a0, a1), z = Math.max(a0, a1), cs = span();
      band.style.left = cs[0].x + 'px'; band.style.width = (cs[cs.length - 1].x + cs[cs.length - 1].w - cs[0].x - 2) + 'px';
      band.style.top = Y(s) + 'px'; band.style.height = Math.max(4, (z - s) * C.PXM) + 'px';
    };
    upd();
    const mm = (m) => { a1 = clamp(rowAt(m.clientY), C.D.from, C.D.to); last = colAt(m.clientX - r.left) || last; upd(); };
    const mu = () => {
      removeEventListener('mousemove', mm); removeEventListener('mouseup', mu); band.remove();
      const s = Math.min(a0, a1), z = Math.min(Math.max(a0, a1), 1435), cs = span();
      if (z - s < step) { toast('Drag over the hours you want to change.', 'bad'); return; }
      const tables = cs.map((c) => C.TBL[c.id]), mine = tables.filter((t) => t.paintable);
      if (!mine.length) { toast('You may not change the open and closed times of ' + (tables.length > 1 ? 'these fields.' : tables[0].name + '.'), 'bad'); return; }
      paintHours(mine, day.date, s, z, tables.filter((t) => !t.paintable));
    };
    addEventListener('mousemove', mm); addEventListener('mouseup', mu);
  }
  async function sendHours(fd) {
    let r, j = {};
    try {
      r = await fetch(C.D.urls.paint, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': CSRF, Accept: 'application/json' }, body: fd });
      j = await r.json();
    } catch (err) { toast('That did not work. Nothing was changed.', 'bad'); return null; }
    if (r.status === 409 && j.assigned) { // painting not available over a shift: unassign, or keep it (flagged)
      const a = await ask(j.assigned.map((x) => x.referee + ' is assigned to ' + x.code + ' at ' + x.start), { title: 'These referees have shifts then', button: 'Unassign them', cancel: 'Keep the shift (⚠)', strong: false });
      fd.set(a.ok ? 'unassign' : 'keep', j.assignment_token);
      return sendHours(fd);
    }
    if (!r.ok || !j.ok) {
      toast((j.errors && j.errors.join(' ')) || j.error || 'That did not work. Nothing was changed.', 'bad');
      if (j.stale) showLatest();
      if (r.status === 409 || r.status === 423) await reload();
      return null;
    }
    await reload();
    return j;
  }
  /* ---- moving matches to another table is the regular gesture (P-C12): no special mode ---- */
  async function moveMatches(base, hours) { // hours: {source, since} when a table is out from a time on; every match left on it moves, or none does
    const pre = await post(C.D.urls.moveColumn, Object.assign({}, base, { preview: true }));
    if (pre.status !== 200 || !pre.json.ok) { toast((pre.json.errors && pre.json.errors.join(' ')) || pre.json.error || 'That did not work. Nothing was changed.', 'bad'); return; }
    const j = pre.json;
    const refused = j.refused.map((r) => r.code + ': refused: ' + r.messages.join('; '));
    const lines = [].concat(
      j.availability,
      j.moved.map((r) => r.code + ': moves to ' + j.target),
      j.confirm.map((r) => r.code + ': needs your confirmation: ' + r.messages.join('; ')),
      refused);
    if (hours && refused.length) { toast('Nothing moved: ' + refused.length + ' match' + (refused.length === 1 ? '' : 'es') + ' cannot go to ' + j.target + ' · ' + refused.join(' · '), 'bad'); return; }
    if (!j.moved.length && !j.confirm.length) { toast('Nothing can move to ' + j.target + ': ' + (lines.join(' · ') || 'no matches'), 'bad'); return; }
    // One confirmation: the hours go along only when the tick (off by default) says so.
    const opts = { title: 'Move to ' + j.target + '?', button: j.confirm.length ? 'Move them anyway' : 'Move them', strong: j.confirm.some((r) => r.level === 'red') };
    if (hours) {
      const src = C.TBL[hours.source], at = hours.since.slice(11);
      opts.tick = { label: 'Also move ' + src.name + "'s hours from " + at + ' on to ' + j.target + ': ' + j.target + ' gets them from then on and ' + src.name + ' has none from then on.' };
    }
    const a = await ask(lines, opts);
    if (!a.ok) return;
    const moveHours = !!(hours && a.tick);
    const r = await post(C.D.urls.moveColumn, Object.assign({}, base, { move_hours: moveHours ? 1 : 0, confirm: j.confirm.map((x) => x.id) }));
    if (r.status === 200 && r.json.ok && r.json.applied) { toast('Moved ' + r.json.moved.length + ' match' + (r.json.moved.length === 1 ? '' : 'es') + ' to ' + r.json.target + (r.json.refused.length ? ' · ' + r.json.refused.length + ' stayed' : ''), 'ok'); }
    else if (r.status === 200 && r.json.ok) toast('Nothing moved: ' + r.json.refused.concat(r.json.confirm).map((x) => x.code + ': ' + x.messages.join('; ')).join(' · '), 'bad');
    else toast((r.json.errors && r.json.errors.join(' ')) || 'That did not work.', 'bad');
    await reload();
  }
  async function offerMove(from) { // after closing hours: "Move the 6 matches from 14:00 on -> pick a table" or leave them (they show a warning)
    for (const [id, info] of Object.entries(from || {})) {
      const src = C.TBL[+id]; if (!src) continue;
      const others = C.D.tables.filter((t) => t.id !== +id && t.group === src.group).map((t) => [t.id, t.name]);
      if (!others.length) continue;
      const at = info.since.slice(11);
      const a = await ask([info.count + ' match' + (info.count === 1 ? '' : 'es') + ' on ' + src.name + ' no longer fit its hours, from ' + at + ' on. They all move, or none does.', 'Leave them and they show a warning.'],
        { title: 'Move the ' + info.count + ' match' + (info.count === 1 ? '' : 'es') + '?', button: 'Move them to the field below', strong: false, select: { label: 'Field', options: others } });
      if (a.ok && a.value) await moveMatches({ source: +id, target: +a.value, since: info.since }, { source: +id, since: info.since });
    }
  }
  async function paintHours(tables, date, s, z, skipped) {
    const fd = new URLSearchParams();
    tables.forEach((t) => fd.append('fields', t.paintId != null ? t.paintId : t.id));
    (S.everyDay ? C.D.days.map((d) => d.date) : [date]).forEach((d) => fd.append('dates', d));
    fd.set('mode', S.hoursMode); fd.set('start', hhmm(s)); fd.set('end', hhmm(z));
    fd.set('digests', JSON.stringify(Object.fromEntries(tables.map((t) => [t.paintId != null ? t.paintId : t.id, t.digest]))));
    const j = await sendHours(fd);
    if (!j) return;
    let msg = 'Saved · ' + j.message;
    if (j.stranded) msg += ' · ' + j.stranded + (j.stranded === 1 ? ' match or run' : ' matches or runs') + ' now sit outside the open times of their field; they stay where they are';
    if (j.note) msg += ' · ' + j.note;
    if (skipped.length) msg += ' · not changed (not yours): ' + skipped.map((t) => t.name).join(', ');
    toast(msg, 'ok', () => undoHours(j.undo));
    if (j.stranded_from && Object.keys(j.stranded_from).length) await offerMove(j.stranded_from);
  }
  async function undoHours(undo) {
    const fd = new URLSearchParams();
    undo.fields.forEach((id) => fd.append('fields', id));
    fd.set('mode', undo.mode); fd.set('digests', undo.digests); fd.set('snapshot', undo.snapshot);
    const j = await sendHours(fd);
    if (j) toast(j.message, 'ok');
  }
  function setZoom(on) {
    S.zoom = on; C.PXM = PXM_BASE * (on ? 3 : 1);
    if (S.view === 'calendar') renderGrid();
  }
  /* ---- the Fields & rooms page (VENUE): open a column, paint its hours, filter the groups ---- */
  function selectColumn(id, quiet) {
    S.col = id != null && C.TBL[id] ? id : null;
    const paintable = S.col != null && !!C.TBL[S.col].paintable && !C.D.archived;
    $('[data-hours-bar]').hidden = !paintable;
    host().classList.toggle('paintmode', paintable);
    if (!quiet) root.dispatchEvent(new CustomEvent('rcj-calendar-column', { detail: { id: S.col } }));
    C.renderAll();
  }
  /* A press on a column: another column opens it; the open one paints its hours (Open / Closed as set in the Hours bar). */
  function venueDown(e, body, day, cols) {
    if (e.button !== 0 || S.view !== 'calendar' || e.target.closest('.cal2-ev, .cal2-band, .cal2-bandlbl, .cal2-blk')) return;
    const x = e.clientX - body.getBoundingClientRect().left;
    const c = cols.find((k) => !k.col && x >= k.x && x < k.x + k.w);
    if (!c || S.newCols) return;
    if (c.id !== S.col) { selectColumn(c.id); return; }
    if (C.TBL[c.id].paintable && !C.D.archived) startPaint(e, body, day, [c]);
    else toast('You may not change the open and closed times of ' + C.TBL[c.id].name + '.', 'bad');
  }
  function showFromList(e) {
    S.picks = new Set(e.detail.values);
    showSummary();
    if (S.col != null && !sliceTables().some((t) => t.id === S.col)) selectColumn(null);
    else C.renderAll();
  }
  function showSummary() {
    const s = $('[data-show-summary]');
    if (!s) return;
    const names = [...S.picks].map((v) => {
      const box = $('#cal2-show input[value="' + CSS.escape(v) + '"]');
      const label = box && $('label[for="' + box.id + '"]');
      return label ? label.textContent.trim().replace(/^.*\(([^)]+)\)$/, '$1') : v;
    });
    s.textContent = 'Show: ' + (!names.length ? 'all' : names.length <= 3 ? names.join(', ') : names.length + ' picked');
  }
  function setPaint(on) {
    S.paint = on;
    if (on && S.area) setArea(false);
    const b = $('[data-paint-btn]'); b.setAttribute('aria-pressed', on ? 'true' : 'false');
    $('[data-hours-bar]').hidden = !on;
    host().classList.toggle('paintmode', on);
    if (S.view === 'calendar') renderGrid(); // empty columns widen while painting
    if (!on && S.zoom) { $('[data-hours-zoom]').checked = false; setZoom(false); }
  }
  function startArea(e, body) {
    if (e.button !== 0) return;
    e.preventDefault();
    const hostEl = host(), hr = hostEl.getBoundingClientRect();
    const x0 = e.clientX, y0 = e.clientY;
    const box = h('div', { class: 'cal2-areasel' }); document.body.append(box);
    const upd = (x) => { box.style.cssText = 'left:' + Math.min(x0, x.clientX) + 'px;top:' + Math.min(y0, x.clientY) + 'px;width:' + Math.abs(x.clientX - x0) + 'px;height:' + Math.abs(x.clientY - y0) + 'px'; };
    const mm = (x) => upd(x);
    const mu = (x) => {
      removeEventListener('mousemove', mm); removeEventListener('mouseup', mu); box.remove();
      const L = Math.min(x0, x.clientX), T = Math.min(y0, x.clientY), R = Math.max(x0, x.clientX), B = Math.max(y0, x.clientY);
      if (!(e.ctrlKey || e.metaKey || e.shiftKey)) S.sel.clear();
      let n = 0;
      for (const el of $$('.cal2-m, .cal2-ev, .cal2-gb', hostEl)) {
        const b = el.getBoundingClientRect();
        if (b.right < L || b.left > R || b.bottom < T || b.top > B || b.right < hr.left) continue;
        const k = el.dataset.key;
        if (k.startsWith('block:')) { realMatches().filter((m) => m.groupKey === el.dataset.block && m.day && m.edit && matchState(m) === 'show').forEach((m) => { S.sel.add(mkey(m)); n++; }); continue; }
        const item = k.startsWith('event:') ? C.EVENT[k.slice(6)] : C.MATCH[k];
        if (item && item.edit && itemState(item) === 'show') { S.sel.add(k); n++; }
      }
      setArea(false); refreshSel(); toast(n + ' selected', 'ok');
    };
    addEventListener('mousemove', mm); addEventListener('mouseup', mu);
  }
  function setArea(on) {
    S.area = on;
    const b = $('[data-select-area]'); b.setAttribute('aria-pressed', on ? 'true' : 'false');
    host().classList.toggle('areamode', on);
  }

  /* A block stands for a whole round: dragging it moves every match of the round you may edit,
     including those a filter hides: those are shown first and the user confirms (D-V3-7). */
  async function moveRound(g, delta) {
    const all = C.D.matches.filter((m) => m.kind === 'match' && m.groupKey === g.key && m.edit);
    const shown = new Set(g.ms.map((m) => m.id));
    const hidden = all.filter((m) => !shown.has(m.id));
    if (hidden.length) {
      // D-V3-7: never move what the user cannot see. Show everything first, then ask.
      C.clearFilters(true);
      toast('The filters were cleared so that the whole round is visible.', 'bad');
      const names = hidden.slice(0, 12).map((m) => m.code + (m.day ? ' (' + m.day + ' ' + hhmm(m.start) + ')' : '')).join(', ') + (hidden.length > 12 ? ' and ' + (hidden.length - 12) + ' more' : '');
      const res = await ask([
        'Warning: ' + hidden.length + ' of the ' + all.length + ' matches of ' + g.name + ' were hidden by your filters: ' + names + '.',
        'The filters are now cleared, so every match of the round is shown behind this window.',
        'Move all ' + all.length + ' matches by ' + (delta > 0 ? '+' : '') + delta + ' minutes? You see a preview of the collisions before anything is saved.',
      ], { title: 'Move the whole round, with everything shown?', button: 'Move all ' + all.length + ' (preview first)', strong: false });
      if (!res.ok) return;
    }
    previewShiftOnGrid(all, delta);
  }

  /* The shift's write (Apply on the shift preview, a drag of selected runs): the first answer is the
     pop-up on top of the calendar ("Move 12 matches: Sat 14:00 -> 14:20 - 2 warnings"), then the
     confirmed request writes exactly that plan; a plan changed or older than 10 minutes asks again. */
  async function shiftSelection(ms, minutes) {
    const rows = ms.map((m) => ({ id: m.id, version: m.version }));
    const what = ms[0].kind === 'run' ? { kind: 'run', runs: rows } : { matches: rows };
    let confirm = {};
    for (let round = 0; round < 4; round++) {
      const r = await post(C.D.urls.shift, Object.assign({}, what, { minutes, confirm }));
      const j = r.json;
      if (r.status === 200 && j.ok) { toast(j.message, 'ok'); await reload(); return true; }
      if (r.status === 409 && j.needs_confirm) {
        // A re-ask's note (the plan expired or changed) is shown, but only real warnings make it "Apply anyway".
        const res = await ask([j.head].concat(j.note ? [j.note] : [], j.warnings), {
          title: j.strong ? 'Needs confirmation' : 'Apply the shift?', semi: true, strong: j.strong,
          button: j.warnings.length ? 'Apply anyway' : 'Apply',
          published: j.published || 0,
        });
        if (!res.ok) return false;
        confirm = { shift: true, strong: !!j.strong, published: !!res.published, token: j.token };
        continue;
      }
      toast(j.message || (j.errors && j.errors.join(' ')) || j.error || 'That did not work.', 'bad');
      if (j.stale) { showLatest(); await reload(); }
      return false;
    }
    return false;
  }

  /* ---- the Shift dialog and drags of a selection or a round block: the preview draws the shifted
     items on the grid and lists the ripple per kind and match. "Shift X too" pulls the match in the
     way into the shift, "Shift these too" every one of a kind, "Move the colliding matches too" all
     of them (the ripple's expand, again and again until nothing new); the rest stays flagged, and a
     match shifted too can be left flagged again. Apply writes it (asking before warnings); Cancel
     leaves everything where it was ---- */
  C.SHIFT = null; // the preview on the grid: {ms, base, minutes, levels, pullable, warnings, collisions}
  function openShift() {
    const ms = selection().filter((s) => s.kind === 'match' || s.kind === 'run').map((s) => s.item);
    const runs = ms.length && ms[0].kind === 'run';
    const dlg = $('#cal2-shift'), err = $('[data-shift-error]');
    err.hidden = true;
    $('[data-shift-what]').textContent = runs
      ? ms.length + ' run' + (ms.length === 1 ? '' : 's') + ', each on its own field. Calendar items in the selection are not shifted.'
      : ms.length + ' match' + (ms.length === 1 ? '' : 'es') + ' of one stage. Calendar items in the selection are not shifted.';
    $('[data-shift-go]').onclick = () => {
      const minutes = parseInt($('[data-shift-minutes]').value, 10);
      if (!minutes || minutes % 5) { err.textContent = 'Enter a shift in steps of 5 minutes.'; err.hidden = false; return; }
      dlg.close();
      previewShiftOnGrid(ms, minutes);
    };
    $('[data-shift-no]').onclick = () => dlg.close();
    dlg.showModal();
  }
  async function previewShiftOnGrid(ms, minutes, expand = false, base = null) {
    const rows = ms.map((m) => ({ id: m.id, version: m.version }));
    const runs = ms[0].kind === 'run';
    const r = await post(C.D.urls.shift, Object.assign(runs ? { kind: 'run', runs: rows } : { matches: rows }, { minutes, preview: true, expand }));
    const j = r.json;
    if (r.status !== 200) {
      toast(j.message || (j.errors && j.errors.join(' ')) || j.error || 'That did not work.', 'bad');
      if (j.stale) { showLatest(); await reload(); }
      return;
    }
    // The shift as the server previewed it: "expand" adds the pulled matches.
    const shifted = runs || !j.matches ? ms : j.matches.map((x) => C.MATCH['match:' + x.id] || { id: x.id, version: x.version, code: x.code, kind: 'match' });
    C.SHIFT = {
      ms: shifted, base: base || new Set(ms.map((m) => m.id)), minutes, levels: j.levels || {},
      pullable: j.pullable || [], warnings: j.warnings || [], collisions: j.collisions || null,
    };
    renderShiftBar();
    if (S.view !== 'calendar') { S.view = 'calendar'; C.renderAll(); } else drawShiftGhosts();
    const first = $('.cal2-shiftghost');
    if (first) first.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  function renderShiftBar() {
    const { ms, minutes, levels, pullable, warnings, collisions } = C.SHIFT, runs = ms[0].kind === 'run';
    const lv = Object.values(levels), red = lv.filter((x) => x === 'red').length, amber = lv.filter((x) => x === 'amber').length;
    $('[data-shift-text]').textContent = (minutes > 0 ? '+' : '') + minutes + ' min: ' + ms.length + (runs ? ' run' + (ms.length === 1 ? '' : 's') : ' match' + (ms.length === 1 ? '' : 'es'))
      + (red ? ', ' + red + ' need' + (red === 1 ? 's' : '') + ' confirmation' : '') + (amber ? ', ' + amber + ' with warnings' : '');
    const box = $('[data-shift-warnings]');
    box.replaceChildren(...(collisions ? rippleRows() : warnings.length ? [h('ul', {}, warnings.map((w) => h('li', {}, w)))] : []));
    box.hidden = !box.childElementCount;
    const pull = $('[data-shift-pull]');
    pull.hidden = !pullable.length;
    pull.textContent = 'Move the colliding matches too (' + pullable.length + ')';
    $('[data-shift-bar]').hidden = false;
  }
  /* The ripple per kind (table, team, referee, ...), each collision per moved match: what it hits,
     "left flagged" unless the match in the way is shifted too; then the matches shifted too. */
  function rippleRows() {
    const { ms, base, collisions } = C.SHIFT, out = [];
    const byKind = new Map();
    for (const c of collisions) { if (!byKind.has(c.kind)) byKind.set(c.kind, []); byKind.get(c.kind).push(c); }
    const btn = (attrs, text, onclick) => h('button', Object.assign({ type: 'button', class: 'btn btn-sm', onclick }, attrs), text);
    for (const [kind, rows] of byKind) {
      const pull = [...new Map(rows.filter((c) => c.pull).map((c) => [c.other.id, c.other])).values()];
      out.push(h('div', { class: 'cal2-ripple', 'data-ripple-kind': kind },
        h('strong', {}, rows[0].name + ' · ' + rows.length), ' ',
        pull.length ? btn({ 'data-ripple-kind-pull': '' }, 'Shift these too (' + pull.length + ')', () => shiftToo(pull)) : null,
        h('ul', {}, rows.map((c) => h('li', { 'data-ripple-row': c.match },
          c.code + ': ' + c.message + ' ', h('em', { class: 'cal2-muted' }, 'left flagged'), ' ',
          c.pull ? btn({ 'data-ripple-pull': c.other.id }, 'Shift ' + c.other.code + ' too', () => shiftToo([c.other])) : null)))));
    }
    const pulled = ms.filter((m) => !base.has(m.id));
    if (pulled.length) {
      out.push(h('div', { class: 'cal2-ripple', 'data-ripple-pulled': '' },
        h('strong', {}, 'Shifted too · ' + pulled.length), ' ',
        pulled.length > 1 ? btn({}, 'Leave them all flagged', () => leaveFlagged(pulled)) : null,
        h('ul', {}, pulled.map((m) => h('li', {}, (m.code || '') + ' ', btn({ 'data-ripple-leave': m.id }, 'Leave flagged', () => leaveFlagged([m])))))));
    }
    return out;
  }
  function shiftToo(others) {
    const have = new Set(C.SHIFT.ms.map((m) => m.id));
    const add = others.filter((o) => !have.has(o.id)).map((o) => C.MATCH['match:' + o.id] || { id: o.id, version: o.version, code: o.code, kind: 'match' });
    previewShiftOnGrid(C.SHIFT.ms.concat(add), C.SHIFT.minutes, false, C.SHIFT.base);
  }
  function leaveFlagged(ms) {
    const drop = new Set(ms.map((m) => m.id));
    previewShiftOnGrid(C.SHIFT.ms.filter((m) => !drop.has(m.id)), C.SHIFT.minutes, false, C.SHIFT.base);
  }
  function pullColliding() {
    if (C.SHIFT) previewShiftOnGrid(C.SHIFT.ms, C.SHIFT.minutes, true, C.SHIFT.base);
  }
  function drawShiftGhosts() {
    $$('.cal2-shiftghost').forEach((x) => x.remove());
    const keys = new Set(C.SHIFT ? C.SHIFT.ms.map(mkey) : []);
    $$('[data-key]').forEach((el) => el.classList.toggle('cal2-shifting', keys.has(el.dataset.key)));
    if (!C.SHIFT || !C.G) return;
    const shifted = new Map(C.SHIFT.ms.map((m) => [mkey(m), m]));
    // One outline per card on the grid, in the card's column (Show by People or Team has a
    // copy per person or team), on the day and at the time Apply saves: a shift can cross midnight.
    for (const card of $$('.cal2-dbody .cal2-card[data-key]')) {
      const m = shifted.get(card.dataset.key);
      if (!m) continue;
      const total = m.start + C.SHIFT.minutes, days = Math.floor(total / 1440), s = total - days * 1440;
      const body = $('.cal2-dbody[data-day="' + plusDays(card.closest('.cal2-dbody').dataset.day, days) + '"]');
      if (!body) continue;
      const lv = C.SHIFT.levels[m.id] || 'ok';
      body.append(h('div', {
        class: 'cal2-ghost cal2-ghost-one cal2-shiftghost ' + (lv === 'red' ? 'bad' : lv === 'amber' ? 'warn' : 'ok'),
        style: 'left:' + card.style.left + ';width:' + card.style.width + ';top:' + Y(s) + 'px;height:' + m.dur * C.PXM + 'px',
        title: (m.code || '') + ' ' + hhmm(m.start) + ' → ' + hhmm(s),
      }, hhmm(s) + ' ' + (m.code || '')));
    }
  }
  function endShiftPreview() {
    C.SHIFT = null;
    $('[data-shift-bar]').hidden = true;
    drawShiftGhosts();
  }
  async function applyShift() {
    if (!C.SHIFT) return;
    const { ms, minutes } = C.SHIFT;
    endShiftPreview();
    await shiftSelection(ms, minutes);
  }

  // For the other files of the calendar.
  Object.assign(C, {
    startDrag, endDrag, clearGhost, onOver, onDrop, startDraw, startPaint, setZoom, selectColumn, venueDown,
    showFromList, showSummary, setPaint, startArea, setArea, openShift, pullColliding, drawShiftGhosts,
    endShiftPreview, applyShift,
  });
})();
