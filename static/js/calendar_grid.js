/* The tournament calendar, part 2 of 4 (see calendar_core.js): drawing the grid (days, columns,
 * bands, cards, round blocks, the proposed layer), a click on an item, the read-only pop-up, the
 * selection with its bar and shift-click range, and the Reminders panel.
 */
(() => {
  'use strict';
  const C = window.RCJCalendarParts;
  if (!C) return; // no calendar on this page
  const {
    root, $, $$, VENUE, WINDOW, RO, PUB_WORDS, S, bulk, hhmm, h, realMatches, realEvents, mkey, realKey, hue,
    matchState, eventState, selLeague, gridFor, toast, ask, post, shownDays, Y, sliceTables, inLane, columns,
    laneLayout, timeSpan, itemName, scopeText, badge, hasLabel, labelClass, eventStyle, cardsIn, hasBand, bandRuns, missingSeats,
    teamsText, roleMark, peopleTitle, cardBody, fill,
  } = C;

  /* ---- rendering the grid ---- */
  const host = () => $('[data-calendar-host]');
  /* ---- the proposed layer (P-C16): events the Add events screen will create, drawn hatched on the
     real calendar. They have negative ids, can be dragged (time and table) and resized (bottom
     edge) and are never saved by the calendar: the form owns them (see add_events.js). Items:
     {id, name, day, start, end, tables: [ids], level: 'ok'|'amber'|'red', reasons: []}. ---- */
  const PROP = { items: [] };
  const propChanged = () => window.dispatchEvent(new CustomEvent('rcj-proposed-change', { detail: { items: PROP.items.map((i) => Object.assign({}, i)) } }));
  function drawProposed(body, day, cols, side) {
    const colOf = (id) => cols.find((c) => c.id === id);
    for (const p of PROP.items.filter((i) => i.day === day.date)) {
      const cs = (p.tables || []).map(colOf).filter((c) => c && !c.col);
      // In a column it shares the width with the cards it overlaps (side by side, never on top).
      const slot = (c) => side.get('prop:' + p.id + ':' + c.id) || { i: 0, n: 1 };
      const spots = cs.length ? cs.map((c) => ({ x: c.x + slot(c).i * c.w / slot(c).n, w: c.w / slot(c).n, c })) : [{ x: 2, w: Math.max(C.LW - 4, 60), c: null }];
      for (const sp of spots) {
        const rs = h('i', { class: 'cal2-prop-rs', title: gettext('Drag to change the length') });
        const el = h('div', { class: 'cal2-prop ' + (p.level || 'ok'), role: 'group', 'data-prop': p.id, tabindex: '0',
          title: p.name + ' · ' + hhmm(p.start) + '-' + hhmm(p.end) + (p.reasons && p.reasons.length ? ' · ' + p.reasons.join('; ') : ''),
          style: 'left:' + sp.x + 'px;width:' + sp.w + 'px;top:' + Y(p.start) + 'px;height:' + Math.max(8, (p.end - p.start) * C.PXM - 1) + 'px' },
        h('b', {}, p.name), h('span', { class: 'tm' }, hhmm(p.start) + '-' + hhmm(p.end)), rs);
        el.addEventListener('mousedown', (x) => startPropDrag(x, p, body, cols, el === rs ? 'resize' : x.target === rs ? 'resize' : 'move'));
        body.append(el);
      }
    }
  }
  function startPropDrag(e, p, body, cols, mode) {
    if (e.button !== 0) return;
    e.preventDefault(); e.stopPropagation();
    const r = body.getBoundingClientRect(), x0 = e.clientX, y0 = e.clientY, s0 = p.start, e0 = p.end, dur = p.end - p.start;
    let moved = false;
    // setProposed (a check answering mid-drag) replaces the items: keep moving the live one.
    const id = p.id;
    let last = null;
    const mm = (x) => {
      last = x;
      p = PROP.items.find((i) => i.id === id) || p;
      const dm = Math.round((x.clientY - y0) / C.PXM / 5) * 5;
      if (Math.abs(x.clientY - y0) > 2 || Math.abs(x.clientX - x0) > 2) moved = true; // down or sideways (another column or day)
      if (mode === 'resize') p.end = Math.max(p.start + 5, Math.min(C.D.to, e0 + dm));
      else {
        p.start = Math.max(C.D.from, Math.min(C.D.to - dur, s0 + dm)); p.end = p.start + dur;
        // Several days side by side: the day under the pointer is the item's day.
        const under = C.G.days.length > 1 && [...host().querySelectorAll('.cal2-dbody[data-day]')]
          .find((b) => { const q = b.getBoundingClientRect(); return x.clientX >= q.left && x.clientX < q.right; });
        if (under) p.day = under.dataset.day;
        const left = under ? under.getBoundingClientRect().left : r.left;
        const col = cols.find((c) => !c.col && x.clientX - left >= c.x && x.clientX - left < c.x + c.w);
        if (col && (p.tables || []).length === 1) p.tables = [col.id];
      }
      renderGrid();
    };
    const mu = () => { removeEventListener('mousemove', mm); removeEventListener('mouseup', mu); if (moved) { mm(last); propChanged(); } };
    addEventListener('mousemove', mm); addEventListener('mouseup', mu);
  }
  C.G = null; // geometry of the last render
  C.gridW = 0; // the host's width when the last render ended: the resize observer re-renders only for another one
  function renderGrid() {
    const el = host();
    const sl = el.scrollLeft, st = el.scrollTop;
    el.replaceChildren();
    const days = shownDays();
    const cols = columns(days, el.clientWidth || 1000);
    const total = C.LW + cols.reduce((a, c) => a + c.w, 0);
    const rows = (C.D.to - C.D.from), height = rows * C.PXM;
    const league = selLeague();
    C.G = { days, cols, league, lw: C.LW };
    const cal = h('div', { class: 'cal2-cal' });
    const gut = h('div', { class: 'cal2-gut' }, h('div', { class: 'cal2-ghd' }));
    const gb = h('div', { class: 'cal2-gbody', style: 'height:' + height + 'px' });
    for (let m = Math.ceil(C.D.from / 60) * 60; m <= C.D.to; m += 60) gb.append(h('div', { class: 'cal2-tick' + (m === C.D.from ? ' first' : ''), style: 'top:' + Y(m) + 'px' }, hhmm(m)));
    gut.append(gb); cal.append(gut);
    C.G.gutter = gb; // band labels with no empty column go here
    for (const day of days) cal.append(renderDay(day, cols, total, height, league));
    el.append(cal);
    el.scrollLeft = sl; el.scrollTop = st;
    C.gridW = el.clientWidth;
    if (C.SHIFT) C.drawShiftGhosts();
  }
  /* Runs of neighbouring columns of one group (Soccer fields, Rooms, Referees...): the header above their names. */
  function groupRuns(cols) {
    const runs = [];
    for (const c of cols) {
      const t = C.TBL[c.id], last = runs[runs.length - 1];
      if (last && last.group === t.group) last.n++; else runs.push({ group: t.group, label: t.groupLabel || '', n: 1 });
    }
    return runs;
  }
  function renderDay(day, cols, total, height, league) {
    const g = h('div', { class: 'cal2-dg', style: 'width:' + total + 'px' });
    const test = (t) => C.TBL[t.id] && C.TBL[t.id].test;
    const tpl = (C.LW ? C.LW + 'px ' : '') + cols.map((c) => c.w + 'px').join(' ');
    let at = 0;
    g.append(h('div', { class: 'cal2-dhead' },
      // A narrow small-calendar day reads "Sat 10 Apr"; a day outside the tournament dates is marked.
      h('div', { class: 'cal2-dtitle' + (day.outside ? ' outside' : '') }, WINDOW && total < 180 && day.short ? day.short : day.full),
      h('div', { class: 'cal2-grow', style: 'grid-template-columns:' + tpl },
        C.LW ? h('div', { class: 'cal2-gh' }) : null,
        groupRuns(cols).map((r) => {
          const span = cols.slice(at, at + r.n).reduce((a, c) => a + c.w, 0), first = at === 0;
          at += r.n;
          return h('div', { class: 'cal2-gh' + (first ? '' : ' gs'), style: 'grid-column:span ' + r.n, title: r.label }, span > 50 ? r.label : '');
        })),
      h('div', { class: 'cal2-lhead', style: 'grid-template-columns:' + tpl },
        C.LW ? h('div', { class: 'cal2-lh lane' }, gettext('Calendar items')) : null,
        cols.map((c) => {
          const t = C.TBL[c.id], small = VENUE ? [t.typeLine, test(c) ? gettext('test') : ''].filter(Boolean).join(' · ') : test(c) ? gettext('test') : t.badge;
          const cls = 'cal2-lh' + (test(c) ? ' test' : '') + (c.col ? ' coll' : '') + (c.gs ? ' gs' : '') + (c.w < 40 ? ' narrow' : '') + (t.proposed ? ' cal2-lhnew' : ''); // not translated
          if (t.proposed) return h('div', { class: cls, title: fill(gettext('%(name)s: added when you save'), { name: t.name }) }, h('span', {}, t.name), h('small', {}, t.typeLine || gettext('new')));
          if (VENUE && !c.col) { // a button: opens the location's panel
            return h('button', { type: 'button', class: cls + ' cal2-lhbtn' + (S.col === c.id ? ' pick' : ''), 'aria-pressed': S.col === c.id ? 'true' : 'false',
              title: fill(gettext('Open %(name)s: name, type, leagues, hours'), { name: t.name }), onclick: () => C.selectColumn(c.id) },
            h('span', { class: 'cal2-lhname' }, h('b', { title: t.name }, t.name), h('i', { class: 'cal2-pen', 'aria-hidden': 'true' }, '✎')), small ? h('small', {}, small) : null);
          }
          return h('div', { class: cls,
            title: c.col ? fill(gettext('%(name)s: everything is hidden by the filter'), { name: t.name })
              : test(c) ? fill(gettext('%(name)s (test field)'), { name: t.name }) : t.name },
          c.col ? '' : h('span', {}, t.short || t.name, roleMark(t.mark)), c.col || !small ? null : h('small', {}, small));
        }))));
    const body = h('div', { class: 'cal2-dbody', 'data-day': day.date, style: 'height:' + height + 'px' });
    if (C.LW) body.append(h('div', { class: 'cal2-lanebg', style: 'width:' + C.LW + 'px' }));
    // grid lines: the selected league's slot length on a day it has a start, else 15 minutes
    const grid = gridFor(league, day.date);
    const first = grid.anchor + Math.ceil((C.D.from - grid.anchor) / grid.step) * grid.step;
    for (let t = first; t <= C.D.to; t += grid.step) {
      body.append(h('div', { class: 'cal2-gl' + (t % 60 === 0 ? ' hr' : ''), style: 'top:' + Y(t) + 'px' }));
    }
    for (const c of cols) {
      const t = C.TBL[c.id];
      body.append(h('div', { class: 'cal2-col' + (test(c) ? ' test' : '') + (c.col ? ' coll' : '') + (c.empty ? ' empty' : '') + (c.gs ? ' gs' : '') + (t.proposed ? ' cal2-colnew' : '') + (VENUE && S.col === c.id ? ' pick' : ''), style: 'left:' + c.x + 'px;width:' + c.w + 'px' }));
      if (c.col) continue;
      const spans = t.windows[day.date];
      if (Object.prototype.hasOwnProperty.call(t.windows, day.date)) { // closed outside the playing times
        const open = (spans || []).slice().sort((a, b) => a[0] - b[0]);
        let from = C.D.from;
        for (const [a, b] of open) { // the field's available windows get a light green tint
          const lo = Math.max(a, C.D.from), hi = Math.min(b, C.D.to);
          if (hi > lo) body.append(h('div', { class: 'cal2-open', style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(lo) + 'px;height:' + (hi - lo) * C.PXM + 'px' }));
        }
        for (const [a, b] of open.concat([[C.D.to, C.D.to]])) {
          if (a > from) body.append(h('div', { class: 'cal2-closed', style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(from) + 'px;height:' + (Math.min(a, C.D.to) - from) * C.PXM + 'px' }));
          from = Math.max(from, b);
        }
      }
    }
    const colOf = (id) => cols.find((c) => c.id === id);
    const ids = new Set(cols.filter((c) => !c.col).map((c) => c.id));
    const events = C.D.events.map((e) => ({ e, seg: e.segments.find((s) => s.day === day.date) }))
      .filter((x) => x.seg && eventState(x.e) !== 'hide');
    const items = C.D.matches.filter((m) => m.day === day.date && m.table != null && matchState(m) !== 'hide' && colOf(m.table) && !colOf(m.table).col);
    const cards = S.level === 'blocks' ? items.filter((x) => x.scope) : items;
    // Cards at the same time in one column sit side by side (a double-booked person, a clash on a
    // field, a proposed item on a match): one layout per column for matches, item cards and proposed items.
    const side = new Map();
    for (const c of cols) {
      const mine = [
        ...cards.filter((m) => m.table === c.id).map((m) => ({ k: m, s: m.start, e: m.start + m.dur })),
        ...events.filter(({ e }) => e.kind !== 'count' && cardsIn(e).includes(c.id)).map(({ e, seg }) => ({ k: 'event:' + e.id + ':' + c.id, s: seg.start, e: seg.end })),
        ...PROP.items.filter((p) => p.day === day.date && (p.tables || []).includes(c.id)).map((p) => ({ k: 'prop:' + p.id + ':' + c.id, s: p.start, e: p.end })),
      ];
      const lay = laneLayout(mine);
      for (const x of mine) side.set(x.k, lay.get(x.k));
    }
    drawProposed(body, day, cols, side);
    const evClass = (e) => labelClass(e) + (eventState(e) === 'grey' ? ' dim' : '') + (e.draft ? ' draft' : '') + (e.cancelled ? ' cancelled' : '') + (e.pub === 'changed' ? ' chg' : '') + (S.sel.has('event:' + e.id) ? ' sel' : '') + (C.FLASH.has('event:' + e.id) ? ' flash' : ''); // not translated
    const evTitle = (e, seg) => e.name + ' · ' + scopeText(e.scope) + ' · ' + hhmm(seg.start) + '-' + hhmm(seg.end) + (e.info ? ' · ' + gettext('info only') : '') + pubNote(e, ' · ') + peopleTitle(e.people);
    function wireEvent(el, e, seg, from = null) { // select, open; drag to another time, and from a location's column to another location
      const ed = e.edit && e.segments.length === 1 && !WINDOW;
      wireItem(el, 'event:' + e.id, e.url, !!e.url); // Cancelled items open for Reinstate, but never drag.
      if (ed) {
        el.setAttribute('draggable', 'true');
        el.addEventListener('dragstart', (x) => C.startDrag(x, { kind: 'event', obj: e, from, grab: x.clientY - el.getBoundingClientRect().top, dur: seg.end - seg.start, key: 'event:' + e.id }, el));
        el.addEventListener('dragend', C.endDrag);
      }
      return el;
    }
    /* The widest run of neighbouring columns among `cs` with no card between s and e (null: none wide enough). */
    function widestFree(cs, date, s, e) {
      const busy = (c) => C.D.matches.some((m) => m.table === c.id && m.day === date && m.start < e && m.start + m.dur > s && matchState(m) !== 'hide')
        || C.D.events.some((x) => (x.held || []).includes(c.id) && eventState(x) !== 'hide' && x.segments.some((g) => g.day === date && g.start < e && g.end > s));
      const runs = [];
      for (const c of cs) {
        const last = runs[runs.length - 1];
        if (busy(c)) runs.push(null);
        else if (last && last.x + last.w === c.x) last.w += c.w;
        else runs.push({ x: c.x, w: c.w });
      }
      const best = runs.filter(Boolean).sort((a, b) => b.w - a.w)[0];
      return best && best.w >= 40 ? best : null;
    }
    for (const { e, seg } of events) { // a band across the columns of the item's scope (lunch, a ceremony)
      if (!hasBand(e) || e.cancelled || cardsIn(e).some((t) => ids.has(t))) continue; // a cancelled item blocks nothing
      const big = e.kind === 'lunch' || e.scope.kind === 'competition', teamOnly = ['team', 'group'].includes(e.scope.kind);
      const words = [e.name, e.scope.kind === 'competition' ? gettext('everyone') : scopeText(e.scope)];
      const where = (e.locations || []).map((t) => (C.TBL[t] || {}).name).filter(Boolean);
      if (where.length) words.push(where.join(', '));
      if (hasLabel(e, 'avoid')) words.push(gettext('Avoid')); else if (hasLabel(e, 'try')) words.push(gettext('Try to avoid'));
      for (const run of bandRuns(e, cols)) {
        body.append(wireEvent(h('div', { class: 'cal2-band ' + (big ? 'big' : 'hatch') + (teamOnly ? ' light' : '') + evClass(e),
          role: 'button', tabindex: '0', 'data-key': 'event:' + e.id, 'aria-label': words.join(', ') + ', ' + timeSpan(seg.start, seg.end),
          title: evTitle(e, seg),
          style: eventStyle(e) + ';left:' + run.x + 'px;width:' + (run.end - run.x) + 'px;top:' + Y(seg.start) + 'px;height:' + (seg.end - seg.start) * C.PXM + 'px' }), e, seg));
        // The words go in the widest stretch of the band's columns with no card then (never over a card), else in the time gutter.
        const free = widestFree(cols.filter((c) => !c.col && c.x >= run.x && c.x + c.w <= run.end), day.date, seg.start, seg.end);
        const lbl = h('div', { class: 'cal2-bandlbl', title: evTitle(e, seg), style: eventStyle(e) + ';left:' + (free ? free.x : 0) + 'px;width:' + (free ? free.w : 44) + 'px;top:' + Y(seg.start) + 'px;height:' + (seg.end - seg.start) * C.PXM + 'px' },
          h('span', {}, words.join(' · ')));
        wireItem(lbl, 'event:' + e.id, e.url, !!e.url); // a click on the words selects the band
        (free ? body : C.G.gutter).append(lbl);
      }
    }
    for (const { e, seg } of events) { // an item holding locations: a card in each of their columns
      for (const t of cardsIn(e)) {
        const c = colOf(t);
        if (!c || c.col) continue;
        const L = side.get('event:' + e.id + ':' + c.id) || { i: 0, n: 1 }, ew = (c.w - 2) / L.n;
        const box = 'left:' + (c.x + 1 + L.i * ew) + 'px;width:' + ew + 'px;top:' + Y(seg.start) + 'px;height:' + ((seg.end - seg.start) * C.PXM - 1) + 'px';
        if (e.kind === 'count') { // a count block: click shows those referees, one column each
          const blk = h('div', { class: 'cal2-blk' + (e.url ? ' cal2-blk-link' : ''), title: e.kindLabel, style: box }, c.w > 60 ? e.name : '');
          if (e.url) {
            blk.setAttribute('role', 'link'); blk.tabIndex = 0;
            blk.addEventListener('click', () => { location.href = e.url; });
            blk.addEventListener('keydown', (x) => { if (x.key === 'Enter') location.href = e.url; });
          }
          body.append(blk);
          continue;
        }
        const px = (seg.end - seg.start) * C.PXM - 1;
        body.append(wireEvent(h('div', { class: 'cal2-ev cal2-card' + (px < 30 ? ' tight' : '') + (missingSeats(e) ? ' short' : '') + (e.edit && e.segments.length === 1 ? '' : ' fixed') + evClass(e),
          role: 'button', tabindex: '0', 'data-key': 'event:' + e.id,
          'aria-label': itemName(e.name, e.cancelled) + ', ' + scopeText(e.scope) + ', ' + C.TBL[c.id].name + ', ' + timeSpan(seg.start, seg.end) + pubNote(e, ', ') + peopleTitle(e.people),
          title: evTitle(e, seg), style: eventStyle(e) + ';' + box },
        e.cancelled ? h('span', { class: 'pill danger' }, gettext('Cancelled')) : null, ...cardBody(e, seg.start, e.name, px, c.w)), e, seg, C.D.by === 'location' ? t : null));
      }
    }
    const lane = events.filter(({ e }) => inLane(e, ids));
    const lay = laneLayout(lane.map(({ e, seg }) => ({ k: e.id, s: seg.start, e: seg.end })));
    for (const { e, seg } of (C.LW ? lane : [])) {
      const L = lay.get(e.id), w = (C.LW - 4) / L.n, ed = e.edit && e.segments.length === 1;
      const el = h('div', { class: 'cal2-ev' + (ed ? '' : ' fixed') + evClass(e),
        role: 'button', tabindex: '0', 'data-key': 'event:' + e.id,
        'aria-label': itemName(e.name, e.cancelled) + ', ' + scopeText(e.scope) + ', ' + timeSpan(seg.start, seg.end) + pubNote(e, ', '),
        title: e.kind === 'count' ? e.kindLabel : evTitle(e, seg),
        style: eventStyle(e) + ';left:' + (2 + L.i * w) + 'px;width:' + (w - 2) + 'px;top:' + Y(seg.start) + 'px;height:' + ((seg.end - seg.start) * C.PXM - 1) + 'px' },
      badge(e), h('b', {}, e.name), e.cancelled ? h('span', { class: 'pill danger' }, gettext('Cancelled')) : '', h('span', { class: 'tm' }, hhmm(seg.start) + '-' + hhmm(seg.end)));
      wireEvent(el, e, seg);
      if (e.kind === 'count' && e.url) { // a count block: click shows those referees, one column each
        el.addEventListener('click', () => { location.href = e.url; });
        el.style.cursor = 'pointer';
      }
      body.append(el);
    }
    if (S.level === 'blocks') renderBlocks(body, items.filter((m) => !m.scope), cols, day);
    for (const m of cards) {
      // A copy in a person's or team's column stands for its item: selecting it selects the item.
      const key = realKey(m);
      const c = colOf(m.table), st = matchState(m), px = m.dur * C.PXM - 1, L = side.get(m);
      const where = C.TBL[m.table].name, teams = teamsText(m);
      const inner = c.w - (C.D.by === 'people' ? 10 : 1), w = inner / L.n;
      const el = h('div', { 'data-pub': m.pub || null, class: 'cal2-m cal2-card k-' + m.kind + (px < 30 || w < 50 ? ' tight' : '') + (missingSeats(m) ? ' short' : '') + (m.problem ? ' problem' : '') + (m.done ? ' done' : '') + (m.pending ? ' pend' : '') + (m.cancelled ? ' cancelled' : '') + (m.outside ? ' outside' : '') + (S.sel.has(key) ? ' sel' : '') + (C.FLASH.has(key) ? ' flash' : '') + (st === 'grey' ? ' dim' : ''),
        role: 'button', tabindex: '0', 'data-key': key, draggable: m.edit && !WINDOW ? 'true' : null,
        'aria-label': itemName(m.code, m.cancelled) + (teams ? ', ' + teams : '') + ', ' + where + ' ' + hhmm(m.start) + pubNote(m, ', ') + peopleTitle(m.people),
        title: m.code + (teams ? ' · ' + teams : '') + ' · ' + where + ' ' + hhmm(m.start) + pubNote(m, ' · ') + (m.problem ? ' · ' + m.problem : '')
          + (m.outside ? ' · outside the tournament dates: move it into the tournament' : '')
          + peopleTitle(m.people),
        style: (m.scope ? eventStyle(m) + ';' : '') + '--lh:' + hue(m) + ';left:' + (c.x + 1 + L.i * w) + 'px;width:' + (w - 1) + 'px;top:' + Y(m.start) + 'px;height:' + px + 'px' },
      m.cancelled ? h('span', { class: 'pill danger' }, gettext('Cancelled')) : null, ...cardBody(m, m.start, m.code, px, w));
      wireItem(el, key, m.url, !!m.url);
      if (m.edit && !WINDOW) {
        el.addEventListener('dragstart', (x) => C.startDrag(x, { kind: 'match', obj: m, grab: x.offsetY, dur: m.dur, key }, el));
        el.addEventListener('dragend', C.endDrag);
      }
      body.append(el);
    }
    if (!WINDOW && !RO) { // the small calendar's only drag is the page's own item (startPropDrag)
      body.addEventListener('dragover', (x) => C.onOver(x, body));
      body.addEventListener('dragleave', (x) => { if (!body.contains(x.relatedTarget)) C.clearGhost(); });
      body.addEventListener('drop', (x) => C.onDrop(x, body));
      body.addEventListener('mousedown', (x) => (VENUE ? C.venueDown(x, body, day, cols) : S.paint ? C.startPaint(x, body, day, cols) : S.area ? C.startArea(x, body) : C.startDraw(x, body, day)));
    }
    g.append(body);
    return g;
  }
  function renderBlocks(body, items, cols, day) {
    const groups = new Map();
    for (const m of items) {
      if (!groups.has(m.groupKey)) groups.set(m.groupKey, { name: m.group, league: m.league, ms: [] });
      groups.get(m.groupKey).ms.push(m);
    }
    for (const [gk, g] of groups) {
      const s = Math.min(...g.ms.map((m) => m.start)), e = Math.max(...g.ms.map((m) => m.start + m.dur));
      const ix = g.ms.map((m) => cols.findIndex((c) => c.id === m.table));
      const a = cols[Math.min(...ix)], z = cols[Math.max(...ix)];
      // A block of runs zooms in but never drags: runs move one at a time (or as a selection).
      const runs = g.ms.some((m) => m.kind === 'run'), n = g.ms.length;
      const counted = fill(runs ? ngettext('%(n)s run', '%(n)s runs', n) : ngettext('%(n)s match', '%(n)s matches', n), { n });
      const values = { round: g.name, counted, n, span: timeSpan(s, e), time: hhmm(s) + '-' + hhmm(e) };
      const editable = !runs && g.ms.every((m) => m.edit);
      const grey = g.ms.every((m) => matchState(m) === 'grey');
      const el = h('div', { class: 'cal2-gb' + (grey ? ' dim' : '') + (g.ms.every((m) => S.sel.has(realKey(m))) ? ' sel' : ''), role: 'button', tabindex: '0',
        draggable: editable ? 'true' : null, 'data-block': gk, 'data-key': 'block:' + gk,
        'aria-label': fill(gettext('%(round)s: %(counted)s, %(span)s. Enter zooms in.'), values),
        title: fill(runs ? gettext('%(round)s: %(counted)s, %(time)s. Click to zoom in. A round of runs does not move as a block: drag the runs themselves.')
          : gettext('%(round)s: %(counted)s, %(time)s. Click to zoom in; drag to move the whole round (you see a preview first).'), values),
        style: '--lh:' + (C.LG[g.league] ? C.LG[g.league].hue : 0) + ';left:' + (a.x + 1) + 'px;width:' + (z.x + z.w - a.x - 2) + 'px;top:' + Y(s) + 'px;height:' + ((e - s) * C.PXM - 1) + 'px' },
      h('b', {}, g.name), h('div', {}, counted + ' · ' + hhmm(s) + '-' + hhmm(e)),
      h('div', {}, C.TBL[a.id].name + (a === z ? '' : ' - ' + C.TBL[z.id].name)));
      const zoom = () => { S.sel.clear(); g.ms.forEach((m) => S.sel.add(realKey(m))); C.setLevel('every'); toast(fill(runs ? ngettext('Zoomed in: %(n)s run of %(round)s selected', 'Zoomed in: %(n)s runs of %(round)s selected', n) : ngettext('Zoomed in: %(n)s match of %(round)s selected', 'Zoomed in: %(n)s matches of %(round)s selected', n), values), 'ok'); };
      el.addEventListener('click', zoom);
      el.addEventListener('keydown', (x) => { if (x.key === 'Enter') { x.preventDefault(); zoom(); } });
      if (editable) {
        el.addEventListener('dragstart', (x) => C.startDrag(x, { kind: 'block', obj: Object.assign({ key: gk }, g), grab: 0, startY: x.clientY, top: s, dur: e - s, key: 'block:' + gk }, el));
        el.addEventListener('dragend', C.endDrag);
      }
      body.append(el);
    }
  }
  /* click, Ctrl/Cmd/Shift-click, Enter and Space on a calendar item */
  function wireItem(el, key, url, openable) {
    if (WINDOW) return; // the small calendar's cards only show what is there
    if (RO) {
      el.addEventListener('click', () => openInfo(key, el));
      el.addEventListener('keydown', (x) => { if (x.key === 'Enter' || x.key === ' ') { x.preventDefault(); openInfo(key, el); } });
      return;
    }
    const open = () => { if (url) location.href = url + (url.includes('?') ? '&' : '?') + 'next=' + encodeURIComponent(location.pathname + location.search); };
    el.addEventListener('click', (x) => {
      if (S.area) return;
      if (x.shiftKey && S.anchor && S.anchor !== key) { selectRange(S.anchor, key); refreshSel(); return; } // never clears
      if (x.ctrlKey || x.metaKey || x.shiftKey) { S.anchor = key; toggleSel(key); return; }
      // A plain click selects just this one, or unselects it when it is the only one (CAL-12 a);
      // Enter or a double click opens it.
      const only = S.sel.size === 1 && S.sel.has(key);
      S.anchor = only ? null : key; S.sel.clear(); if (!only) S.sel.add(key); refreshSel();
    });
    el.addEventListener('dblclick', (x) => { if (!S.area && openable) { x.preventDefault(); open(); } });
    el.addEventListener('keydown', (x) => {
      if (x.key === 'Enter' && openable) { x.preventDefault(); open(); }
      else if (x.key === ' ') { x.preventDefault(); toggleSel(key); }
    });
  }
  /* The read-only calendar's pop-up: what, when, where, for whom, and whether it is cancelled. */
  function openInfo(key, anchor) {
    const it = key.startsWith('event:') ? C.EVENT[key.slice(6)] : C.MATCH[key];
    if (!it || !window.rcj) return;
    const dayName = (d) => (C.D.days.find((x) => x.date === d) || { full: d }).full;
    const place = (ids) => ids.map((t) => (C.TBL[t] || {}).name).filter(Boolean).join(', ');
    const lines = it.cancelled ? [gettext('Cancelled')] : [];
    if (it.scope) {
      it.segments.forEach((s) => lines.push(dayName(s.day) + ', ' + hhmm(s.start) + '–' + hhmm(s.end)));
      lines.push(place(it.locations || []) || gettext('Location to be confirmed'));
      lines.push(it.scope.kind === 'competition' ? gettext('For everyone')
        : interpolate(gettext('For %(audience)s'), { audience: scopeText(it.scope) }, true));
      lines.push(it.kindLabel);
    } else {
      lines.push(dayName(it.day) + ', ' + hhmm(it.start) + '–' + hhmm(it.start + it.dur));
      lines.push(place([it.table]));
      lines.push(it.group + ' · ' + it.code);
      if (it.result) lines.push(interpolate(gettext('Result: %(result)s'), { result: it.result }, true));
    }
    window.rcj.dialog.info({ title: it.scope ? it.name : teamsText(it), lines, anchor, action: pgettext('button', 'Close') });
  }

  function pubNote(m, sep) { return PUB_WORDS[m.pub] ? sep + PUB_WORDS[m.pub] : ''; }

  /* ---- selection ---- */
  function selection() {
    return [...S.sel].map((k) => { const [kind, id] = k.split(':'); return { key: k, kind, id: +id, item: kind === 'event' ? C.EVENT[id] : C.MATCH[k] }; }).filter((s) => s.item);
  }
  /* ---- the Reminders panel (P-C13, REM-B b): one question first, which level; see core/notifications/reminders_describe.py ---- */
  const REM = { open: false, level: 'items', data: null, timer: 0, seq: 0 };
  const remUnits = [['minutes', 1], ['hours', 60], ['days', 1440]];
  const remSplit = (m) => { for (const [u, n] of remUnits.slice().reverse()) if (m % n === 0) return [m / n, u]; return [m, 'minutes']; };
  /* The rows are the shared reminder rows (notifications/_reminder_rows.html + _reminder_at_rows.html, handled
   * by reminder_rows.js): the DOM holds them, nothing is mirrored in a list. */
  const remBox = () => $('[data-rem-rows]');
  const remMinutes = () => $$('[data-reminder-row]', remBox()).filter((r) => !r.closest('template')).map((r) => {
    const v = r.querySelector('input[type=number]'), u = window.RCJReminderRows.unit(r); // the unit is a pick list
    return Math.round(+v.value * remUnits.find((x) => x[0] === u)[1]);
  }).filter((m) => m > 0);
  const remAt = () => $$('input[name="rem_at"]', remBox()).map((i) => i.value).filter(Boolean).map((v) => ({ at: v }));
  const remRows = () => remMinutes().concat(remAt());
  const remLevel = () => {
    const l = REM.data && REM.data.levels.find((x) => x.id === REM.level);
    if (!l) return { type: 'items' };
    return l.type === 'league' ? { type: 'league', league: l.league } : l.type === 'discipline' ? { type: 'discipline', discipline: l.discipline } : { type: l.type };
  };
  const remKeys = () => [...S.sel].filter((k) => /^(match|event|run):/.test(k));
  function remSetRows(minutes, at) {
    const box = remBox(), rowsBox = box.querySelector('[data-reminder-rows]'), list = rowsBox.querySelector('[data-reminder-list]');
    list.replaceChildren();
    for (const m of minutes || []) {
      const [value, unit] = remSplit(m);
      const row = window.RCJReminderRows.append(rowsBox, unit);
      row.querySelector('input[type=number]').value = value;
    }
    const atList = box.querySelector('[data-once-list]');
    atList.replaceChildren();
    for (const v of at || []) {
      const li = h('li', { class: 'mb-1' }), input = h('input', { type: 'datetime-local', name: 'rem_at', class: 'form-control form-control-sm d-inline-block', style: 'width: 14rem' });
      input.value = v;
      li.append(input, ' ', h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary', 'data-once-remove': '' }, gettext('Remove')));
      atList.append(li);
    }
  }
  async function remLoad() {
    const seq = ++REM.seq, keys = remKeys();
    if (!keys.length) { REM.data = null; remRender(); return; }
    const r = await fetch(C.D.urls.reminders + '?items=' + encodeURIComponent(keys.join(',')), { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (seq !== REM.seq) return;
    REM.data = await r.json();
    if (!REM.data.levels.some((l) => l.id === REM.level)) REM.level = 'items';
    { const l = REM.data.levels.find((x) => x.id === REM.level) || { rows: [], at: [] }; remSetRows(l.rows, l.at); }
    remRender();
  }
  function remRender() {
    const box = $('[data-rem]'), d = REM.data;
    $('[data-rem-count]').textContent = d ? fill(gettext('Selected (%(n)s)'), { n: d.selected }) : gettext('Nothing selected');
    const ul = $('[data-rem-selected]'); ul.replaceChildren();
    if (d) for (const c of d.categories) ul.append(h('li', {}, c.label + ' (' + c.count + '): ' + c.items.map((i) => i.name).join(', ') + (c.count > c.items.length ? ' …' : '')));
    const lv = $('[data-rem-levels]'); lv.replaceChildren();
    if (d) for (const l of d.levels) {
      const radio = h('input', { type: 'radio', name: 'rem-level', value: l.id }); radio.checked = l.id === REM.level;
      radio.addEventListener('change', () => { REM.level = l.id; remSetRows(l.rows || [], l.at || []); remRender(); });
      lv.append(h('label', { class: 'cal2-rem-level' }, radio, ' ', h('b', {}, l.label), h('small', { class: 'cal2-muted' }, ' ' + (l.now ? fill(gettext('now: %(reminders)s'), { reminders: l.now }) : gettext('now: none')))));
    }
    const cur = d && d.levels.find((l) => l.id === REM.level);
    $('[data-rem-now]').textContent = !cur ? '' : cur.now ? fill(gettext('Now in effect: %(reminders)s'), { reminders: cur.now }) : gettext('Now in effect: none');
    for (const b of $$('[data-rem-do]')) b.disabled = !d;
    const n = d ? d.selected : 0;
    $('[data-rem-do="replace"]').title = !cur ? ''
      : cur.type === 'items' ? fill(ngettext('Replaces the reminders of %(n)s selected item', 'Replaces the reminders of %(n)s selected items', n), { n })
        : cur.type === 'tournament' ? gettext('Replaces the reminders of the whole tournament')
          : fill(gettext('Replaces the reminders of %(level)s'), { level: cur.label.split(':')[0] });
    remPreview();
  }
  function remPreview() {
    clearTimeout(REM.timer);
    REM.timer = setTimeout(async () => {
      const banner = $('[data-rem-summary]'), ul = $('ul', banner); ul.replaceChildren(); banner.hidden = true;
      if (!REM.data) return;
      const rows = remRows(), verb = 'replace';
      const r = await post(C.D.urls.reminders, { items: remKeys(), level: remLevel(), verb: rows.length ? verb : 'remove', rows, preview: true });
      if (r.json.bullets && r.json.bullets.length) { for (const b of r.json.bullets) ul.append(h('li', {}, b)); banner.hidden = false; }
    }, 150);
  }
  async function remDo(verb) {
    const err = $('[data-rem-error]'); err.hidden = true;
    const rows = remRows();
    if (verb === 'remove') {
      const n = REM.data.selected;
      const text = ngettext('Removes every reminder of %(n)s selected item (or of the chosen level); they fall back to nothing, not to the default.', 'Removes every reminder of %(n)s selected items (or of the chosen level); they fall back to nothing, not to the default.', n);
      const a = await ask([fill(text, { n })], { title: gettext('Remove all reminders?'), strong: true, button: gettext('Remove all reminders') });
      if (!a.ok) return;
    }
    const r = await post(C.D.urls.reminders, { items: remKeys(), level: remLevel(), verb, rows, reminder_token: REM.data.reminder_token });
    if (r.status === 200 && r.json.ok) { toast(gettext('Saved the reminders'), 'ok'); await remLoad(); return; }
    err.textContent = r.json.error || gettext('Could not save.'); err.hidden = false;
    if (r.json.stale) err.append(' ', h('a', { href: location.href, target: '_blank', rel: 'noopener' }, gettext('Open latest version in a new tab')));
  }
  function remToggle(open) {
    REM.open = open;
    const dlg = $('[data-rem]');
    if (open && !dlg.open) dlg.showModal(); else if (!open && dlg.open) dlg.close();
    if (open) { REM.level = 'items'; remLoad(); }
  }

  /* ---- shift-click range (P-C21) ---- */
  function rangePos(dayIndex, tableIndex, tableCount) {
    return dayIndex * (tableCount + 1) + (tableIndex < 0 ? 0 : tableIndex + 1);
  }
  function rangeBetween(a, b, items) {
    const c0 = Math.min(a.pos, b.pos), c1 = Math.max(a.pos, b.pos);
    const t0 = Math.min(a.start, b.start), t1 = Math.max(a.end, b.end);
    return items.filter((i) => i.pos >= c0 && i.pos <= c1 && i.start < t1 && i.end > t0).map((i) => i.key);
  }
  function layoutOf(key) {
    const tabs = sliceTables(), days = shownDays();
    const dayIx = (d) => days.findIndex((x) => x.date === d);
    const colIx = (t) => tabs.findIndex((x) => x.id === t);
    if (key.startsWith('event:')) {
      const e = C.EVENT[+key.split(':')[1]], seg = e && e.segments[0];
      if (!seg || dayIx(seg.day) < 0) return null;
      const held = (e.held || []).map(colIx).filter((i) => i >= 0);
      return { key, pos: rangePos(dayIx(seg.day), held.length ? Math.min(...held) : -1, tabs.length), start: seg.start, end: seg.end };
    }
    const m = C.MATCH[key];
    if (!m || m.day == null || dayIx(m.day) < 0 || colIx(m.table) < 0) return null;
    return { key, pos: rangePos(dayIx(m.day), colIx(m.table), tabs.length), start: m.start, end: m.start + m.dur };
  }
  function selectRange(fromKey, toKey) {
    const a = layoutOf(fromKey), b = layoutOf(toKey);
    if (!a || !b) { S.sel.add(toKey); return; }
    const items = selectable().map(layoutOf).filter(Boolean);
    for (const k of rangeBetween(a, b, items)) S.sel.add(k);
    S.sel.add(toKey);
  }
  function toggleSel(key) { S.sel.has(key) ? S.sel.delete(key) : S.sel.add(key); refreshSel(); }
  function selectable() {
    const keys = [];
    for (const m of realMatches()) if (m.day && m.edit && matchState(m) === 'show') keys.push(mkey(m));
    for (const e of realEvents()) if (e.edit && eventState(e) === 'show') keys.push('event:' + e.id);
    return keys;
  }
  // Everything that can be selected is (or nothing can, the filters hide it all, and something
  // hidden still is): the toggle then unselects.
  function allSelected() {
    return S.sel.size > 0 && selectable().every((k) => S.sel.has(k));
  }
  function refreshSel() {
    for (const el of $$('[data-key]')) {
      const k = el.dataset.key;
      if (k.startsWith('block:')) continue;
      el.classList.toggle('sel', S.sel.has(k));
    }
    for (const el of $$('.cal2-gb')) { // selected: every match of it the filters show is
      const g = C.D.matches.filter((m) => m.groupKey === el.dataset.block && m.day && matchState(m) === 'show');
      el.classList.toggle('sel', g.length > 0 && g.every((m) => S.sel.has(realKey(m))));
    }
    for (const li of $$('[data-item]')) {
      const box = $('[data-row-select]', li);
      if (box) box.checked = S.sel.has(li.dataset.item);
      li.classList.toggle('sel', S.sel.has(li.dataset.item));
    }
    const n = S.sel.size;
    // One badge style for every count in the bar: "[57] selected", "Publish [49]".
    $('[data-sel-count]').replaceChildren(...(n ? [h('span', { class: 'cal2-badge' }, String(n)), ' ' + pgettext('after a number', 'selected')] : [gettext('Nothing selected')]));
    // One button for both: Unselect all once everything that can be selected is.
    $('[data-select-all]').textContent = allSelected() ? gettext('Unselect all') : gettext('Select all');
    // The selection's actions show only with a selection; without one the bar takes no room.
    $('[data-selbar]').classList.toggle('cal2-idle', n === 0);
    $('[data-unplace-btn]').disabled = !C.unplaceable().length;
    const ms = selection().filter((s) => s.kind === 'match' || s.kind === 'run');
    const stages = new Set(ms.map((s) => s.item.stage));
    // Shift: matches of one stage (they shift together, with the preview on the grid), or runs (each on its own field); never both.
    const okShift = ms.length > 0 && ms.every((s) => s.item.edit && s.item.day) && (
      ms.every((s) => s.kind === 'run') ||
      (ms.every((s) => s.kind === 'match') && stages.size === 1 && C.D.stages.some((x) => x.id === [...stages][0])));
    const sb = $('[data-shift-btn]');
    sb.disabled = !okShift;
    sb.title = okShift ? gettext('Move the selected matches or runs earlier or later; the preview draws them on the calendar first (calendar items in the selection stay where they are)')
      : gettext('Select matches of one stage, or runs, that you may move to shift them');
    for (const b of bulk) {
      const btn = $('[data-bulk="' + b.id + '"]');
      if (btn) btn.disabled = b.enabled ? !b.enabled(selection()) : n === 0;
    }
    if (REM.open) remLoad();
    root.dispatchEvent(new CustomEvent('rcj-calendar-selection', { detail: { selection: selection() } }));
  }

  // For the other files of the calendar.
  Object.assign(C, {
    host, PROP, renderGrid, wireItem, openInfo, selection, REM, remBox, remSetRows, remRender, remPreview, remDo,
    remToggle, selectable, allSelected, refreshSel,
  });
})();
