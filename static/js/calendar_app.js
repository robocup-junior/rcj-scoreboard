/* The tournament calendar, part 4 of 4 (see calendar_core.js): the unplaced tray, the filters and
 * the list view, the toolbar's wiring, window.RCJCalendar, the Publish button, the match panel
 * and the first render.
 *
 * Step 8 hook: publishing actions register with window.RCJCalendar.addBulkAction({id, label,
 * enabled(selection), run(selection)}); selection is a list of {key, kind, id, item}. They show
 * in [data-bulk-actions] and run on the current selection, matches and events alike.
 */
(() => {
  'use strict';
  const C = window.RCJCalendarParts;
  if (!C) return; // no calendar on this page
  const {
    root, $, $$, STAGE, EMBED, VENUE, WINDOW, RO, CSRF, S, REVIEW, bulk, hhmm, h, index, realMatches, realEvents,
    fieldName, mkey, hue, worst, chip, matchState, eventState, itemState, BY_KEYS, syncUrl, toast, ask, post,
    ARCHIVED, submit, write, reload, pickOf, pickSet, syncDaySelect, winDays, SLICE, sliceKey, sliceTables, applySlice,
    teamsText, host, PROP, renderGrid, wireItem, openInfo, selection, REM, remBox, remSetRows, remRender, remPreview,
    remDo, remToggle, selectable, allSelected, refreshSel, startDrag, endDrag, setZoom, selectColumn, showFromList,
    showSummary, setPaint, setArea, openShift, pullColliding, endShiftPreview, applyShift, fill,
  } = C;

  /* ---- the unplaced tray ---- */
  /* Dropping a placed match or run on the tray (or a match on the fixtures box of the stage page) takes it off the calendar. */
  function unplace(m, send = write) {
    if (m.kind === 'run') return send(C.D.urls.unplace, { kind: 'run', id: m.id, version: m.version });
    return send(C.D.urls.unplace, { match: m.id, version: m.version, stage: STAGE });
  }
  let playedKeys = ''; // the played section's matches at the last render
  function renderTray() {
    const tray = $('[data-tray]'), list = $('[data-tray-list]');
    if (!tray.dataset.wired) {
      tray.dataset.wired = '1';
      tray.addEventListener('dragover', (x) => { if (S.drag && S.drag.kind === 'match' && S.drag.obj.day) { x.preventDefault(); tray.classList.add('over'); } });
      tray.addEventListener('dragleave', () => tray.classList.remove('over'));
      tray.addEventListener('drop', (x) => {
        x.preventDefault(); tray.classList.remove('over');
        const d = S.drag; endDrag();
        if (d && d.kind === 'match' && d.obj.day) unplace(d.obj);
      });
    }
    const waiting = C.D.unplaced.filter((m) => m.edit && matchState(m) !== 'hide');
    const items = S.rounds.size ? waiting.filter((m) => S.rounds.has(m.groupKey)) : waiting;
    // The tray stays while its Rounds filter hides all: the list says so and the filter can be changed.
    tray.hidden = !waiting.length || S.view !== 'calendar';
    $('[data-tray-none]').hidden = !(S.rounds.size && waiting.length && !items.length);
    // Played matches taken off the calendar sit at the top under their own heading.
    const played = [], rest = [];
    for (const m of items) (m.kind === 'match' && m.done ? played : rest).push(m);
    list.replaceChildren(...rest.map(trayItem));
    // With played matches above them, the others are headed "Still to schedule".
    $('[data-tray-rest-head]').hidden = !(played.length && rest.length);
    const box = $('[data-tray-played]'), keys = played.map(mkey).join(' ');
    box.hidden = !played.length;
    $('[data-tray-played-list]').replaceChildren(...played.map(trayItem));
    if (keys !== playedKeys) box.open = true; // collapsed, it opens again when what it holds changes
    playedKeys = keys;
  }
  // The match code (a run's code) is the link to its page; dragging from it drags the item.
  function trayCode(m, bold) {
    const text = bold ? h('b', {}, m.code) : m.code;
    if (!m.url) return text;
    const next = '?next=' + encodeURIComponent(location.pathname + location.search);
    return h('a', { href: m.url + next, draggable: 'false', title: fill(gettext('Open %(name)s'), { name: m.code }) }, text);
  }
  function trayItem(m) {
    // A match here selects like a card (its panel then offers Schedule automatically).
    const key = m.kind === 'match' ? mkey(m) : null;
    const el = h('li', { class: 'cal2-tm' + (key && S.sel.has(key) ? ' sel' : ''), draggable: 'true', tabindex: '0', 'data-key': key, style: '--lh:' + hue(m), title: key ? gettext('Click to select; drag onto the calendar') : gettext('Drag onto the calendar') },
      ...(m.kind === 'run' ? [h('b', {}, m.home), ' · ', trayCode(m, false)] : [trayCode(m, true), ' ', m.home + ' - ' + m.away]));
    if (key) wireItem(el, key, null, false);
    el.addEventListener('dragstart', (x) => startDrag(x, { kind: 'match', obj: Object.assign({ day: null, start: null, table: null }, m), grab: 0, dur: m.dur, key: mkey(m) }, el));
    el.addEventListener('dragend', endDrag);
    return el;
  }

  /* ---- filters, toggles, list view ---- */
  function renderChips() {
    $('[data-team-summary]').textContent = S.teams.size ? fill(gettext('Teams: %(n)s highlighted'), { n: S.teams.size }) : gettext('Teams: all');
    const lc = $('[data-league-summary]');
    if (lc) {
      const shown = C.D.leagues.filter((l) => worst([chip('d:' + l.discipline), chip('l:' + l.id)]) === 'show');
      lc.textContent = fill(shown.length === C.D.leagues.length ? gettext('Leagues: all')
        : shown.length <= 2 && shown.length ? gettext('Leagues: %(names)s') : gettext('Leagues: %(n)s of %(total)s'),
      { names: shown.map((l) => l.abbrev).join(', '), n: shown.length, total: C.D.leagues.length });
    }
    const rc = $('[data-round-summary]');
    if (rc) rc.textContent = S.rounds.size ? fill(gettext('Rounds: %(n)s picked'), { n: S.rounds.size }) : gettext('Rounds: all');
    const fc = $('[data-field-type-summary]');
    if (fc) {
      const names = C.D.fieldTypes.filter((t) => S.fieldTypes.has(t.code)).map((t) => t.name);
      fc.textContent = fill(!names.length ? gettext('Field types: all') : names.length <= 2 ? gettext('Field types: %(names)s') : gettext('Field types: %(n)s of %(total)s'),
        { names: names.join(', '), n: names.length, total: C.D.fieldTypes.length });
    }
    $('[data-clear-filters]').disabled = !(Object.keys(S.chips).length || S.teams.size || S.rounds.size || S.pub.size || S.fieldTypes.size);
    $$('[data-pub-chip]').forEach((b) => b.setAttribute('aria-pressed', S.pub.has(b.dataset.pubChip) ? 'true' : 'false'));
  }
  const roundList = () => $('.cal2-rounds [data-picklist]');
  function roundsFromList() {
    S.rounds = new Set(roundList().picklist.values());
    renderChips(); renderTray();
  }
  /* The Leagues pick list: the ticked leagues are shown, the others greyed (or hidden with "Hide
     the other leagues"); none ticked is every league. In the URL as before: grey= / hide= l:<id>. */
  const leagueList = () => $('.cal2-leagues [data-picklist]');
  function leaguesFromList() {
    const list = leagueList();
    if (!list || !list.picklist) return;
    const picked = new Set(list.picklist.values().map(Number));
    const others = $('[data-league-others]').checked ? 'hide' : 'grey';
    S.chips = {};
    if (picked.size && picked.size < C.D.leagues.length) {
      // A discipline with no league picked gets its own chip as well: its calendar items scoped to
      // the whole discipline (no teams yet, early planning) follow that chip.
      for (const d of C.D.disciplines) {
        if (!C.D.leagues.some((l) => l.discipline === d.key && picked.has(l.id))) S.chips['d:' + d.key] = others;
      }
      for (const l of C.D.leagues) if (!picked.has(l.id) && !S.chips['d:' + l.discipline]) S.chips['l:' + l.id] = others;
    }
    filtered();
  }
  function applyList() {
    for (const li of $$('[data-item]')) {
      const it = li.dataset.item.startsWith('event:') ? C.EVENT[li.dataset.item.slice(6)] : C.MATCH[li.dataset.item];
      if (!it) continue;
      const st = itemState(it);
      li.hidden = st === 'hide'; li.classList.toggle('is-grey', st === 'grey'); li.dataset.state = st;
      li.classList.toggle('flash', C.FLASH.has(li.dataset.item));
    }
    for (const day of $$('[data-list-day]')) {
      const rows = $$('[data-item]', day);
      const shown = rows.filter((r) => !r.hidden).length;
      day.hidden = (S.day !== 'tour' && day.dataset.listDay !== S.day)
        || (rows.length > 0 && shown === 0 && S.teams.size + Object.keys(S.chips).length + S.pub.size + S.fieldTypes.size > 0);
    }
  }
  /* The list's rows come with the data only while the list is shown (C.LISTED): the switch to it
     reads the data again. reload() calls this when it is done: ``failed`` when it asked for the
     rows and they did not come. */
  function loadList(failed = false) {
    if (S.view !== 'list' || C.LISTED) return;
    const say = (...what) => $('[data-list-host]').replaceChildren(h('p', { class: 'cal2-muted', role: 'status' }, ...what));
    if (failed) {
      const again = h('button', { type: 'button', class: 'btn btn-sm' }, gettext('Try again'));
      again.addEventListener('click', () => { $('[data-view-btn="list"]').focus(); loadList(); });
      say(gettext('The list could not be loaded.') + ' ', again);
      return;
    }
    say(gettext('Loading the list\u2026'));
    if (!C.LOADING) reload(null, false, true);
  }
  function counts() { // a copy in a person's or team's column counts once, as the item it shows
    const ms = realMatches().filter((m) => m.day && matchState(m) !== 'hide').length;
    const es = realEvents().filter((e) => eventState(e) !== 'hide').length;
    const n = VENUE ? sliceTables().length : ms;
    const first = VENUE ? ngettext('%(n)s location', '%(n)s locations', n) : ngettext('%(n)s match', '%(n)s matches', n);
    $('[data-count]').textContent = fill(first, { n }) + ' · ' + fill(ngettext('%(n)s calendar item shown', '%(n)s calendar items shown', es), { n: es });
  }
  function setLevel(level) { S.level = level; renderAll(); }
  function renderAll() {
    if (WINDOW) { renderGrid(); return; }
    $$('[data-view-btn]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.viewBtn === S.view ? 'true' : 'false'));
    if (RO) {
      const empty = !C.D.matches.length && !C.D.events.length;
      host().hidden = empty || S.view !== 'calendar';
      $('[data-list-host]').hidden = empty || S.view !== 'list';
      applyList();
      if (!host().hidden) renderGrid();
      return;
    }
    $$('[data-level-btn]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.levelBtn === S.level ? 'true' : 'false'));
    $$('[data-calendar-only]').forEach((x) => { x.hidden = S.view !== 'calendar'; });
    pickSet('[data-by-select]', C.D.by || 'location');
    const paintBtn = $('[data-paint-btn]');
    if (paintBtn && !C.D.canPaint) paintBtn.hidden = true; // People: the referees' hours; Team: none
    host().hidden = S.view !== 'calendar';
    $('[data-list-host]').hidden = S.view !== 'list';
    syncUrl(); // first: the tray's form links carry the page's current address back (next)
    renderChips(); counts(); renderTray(); applyList();
    if (S.view === 'calendar') renderGrid();
    refreshSel();
  }

  /* Show by Team takes its columns from the filters: the server builds them again. */
  function filtered() {
    if (C.D.by === 'team') { syncUrl(); reload(); } else renderAll();
  }
  function clearFilters(includeDay) {
    S.chips = {}; S.teams.clear(); S.hideOthers = false; S.pub.clear(); S.fieldTypes.clear();
    if (includeDay === true) { S.day = 'tour'; syncDaySelect(); }
    $$('[data-team], [data-league], [data-field-type]').forEach((b) => { b.checked = false; });
    $('[data-hide-others]').checked = false; $('[data-league-others]').checked = false;
    for (const pl of $$('.cal2-teams [data-picklist], .cal2-leagues [data-picklist], .cal2-fieldtypes [data-picklist]')) if (pl.picklist) pl.picklist.refresh();
    S.rounds.clear();
    const rounds = roundList();
    if (rounds && rounds.picklist) rounds.picklist.clear();
    filtered();
  }
  /* The publish bar's items: what Publish would change (core/publish/bar.py counts the same):
     published matches changed since, calendar items not published or changed since. */
  function pendingKeys() {
    return realMatches().filter((m) => m.edit && m.pub === 'changed').map(mkey)
      .concat(realEvents().filter((e) => e.publishable && (e.pub === 'draft' || e.pub === 'changed')).map((e) => 'event:' + e.id));
  }
  // When an item starts ("YYYY-MM-DD hh:mm"; "" without a time), to find the first of a list.
  const whenOf = (key) => {
    const it = key.startsWith('event:') ? C.EVENT[key.slice(6)] : C.MATCH[key];
    const seg = it && (it.segments ? it.segments[0] : it.day ? { day: it.day, start: it.start } : null);
    return seg ? seg.day + ' ' + hhmm(seg.start) : '';
  };
  /* "Review on the calendar": the waiting items selected and blinking; the most urgent one (or
     the first) in view, on its day unless the whole tournament is shown. False when nothing
     waits (nothing drawn yet). */
  function review(focus) {
    const keys = pendingKeys();
    if (!keys.length) return false;
    keys.forEach((k) => S.sel.add(k));
    C.FLASH = new Set(keys);
    const timed = keys.filter(whenOf).sort((a, b) => (whenOf(a) < whenOf(b) ? -1 : whenOf(a) > whenOf(b) ? 1 : 0));
    const first = keys.includes(focus) ? focus : timed[0] || keys[0];
    const day = whenOf(first).slice(0, 10);
    if (S.day !== 'tour' && day && C.D.days.some((d) => d.date === day)) { S.day = day; syncDaySelect(); }
    renderAll();
    const el = S.view === 'list' ? $('[data-item="' + first + '"]') : $('[data-calendar-host] [data-key="' + first + '"]');
    if (el) el.scrollIntoView({ block: 'center', inline: 'center' });
    setTimeout(() => { C.FLASH = new Set(); $$('.flash').forEach((x) => x.classList.remove('flash')); }, 3000);
    return true;
  }
  /* Show by and the People filters: a new history entry once the data arrived; a failure falls
     back to loading the page with that query (it shows the error or the sign-in page). */
  async function showBy(query) {
    if (S.paint) setPaint(false);
    if (S.area) setArea(false);
    const ok = await reload(query, true);
    if (ok === false) location.href = location.pathname + '?' + query.toString();
  }
  /* Day tabs and Calendar / List are a history entry each (Back returns to the last one); the
     filters only replace the current entry. */
  function pushNav() {
    if (!EMBED && !RO) try { history.pushState(null, '', location.href); } catch (e) { /* ignore */ }
  }
  function peopleQuery(form, submitter) {
    const p = new URLSearchParams(location.search);
    for (const key of BY_KEYS.people) p.delete(key);
    for (const [k, v] of new FormData(form, submitter)) if (k !== 'day' && v !== '') p.append(k, v);
    return p;
  }
  /* The grid's size, dragged at its bottom-right corner, is kept for this user (the page only). */
  function wireGridSize() {
    const url = root.dataset.gridSizeUrl, el = host();
    if (!url || !window.ResizeObserver) return;
    let last = el.style.width + '|' + el.style.height, timer;
    const save = (size) => fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF, Accept: 'application/json' },
      body: JSON.stringify(size),
    }).catch(() => { /* the size just is not remembered */ });
    // The grid follows a change of the host's width since its last render (the corner dragged, the
    // window resized), never its first report (the page load) nor a mere height change, and never
    // during a drag. Showing the grid from the List view already rendered it at its width.
    let first = true;
    new ResizeObserver(() => {
      if (first) { first = false; return; }
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (el.clientWidth !== C.gridW && S.view === 'calendar' && !el.hidden && !S.drag) renderGrid();
        const now = el.style.width + '|' + el.style.height;
        if (now === last) return;
        last = now;
        save({ w: parseInt(el.style.width, 10) || null, h: parseInt(el.style.height, 10) || null });
      }, 300);
    }).observe(el);
    const reset = $('[data-grid-reset]');
    if (reset) reset.addEventListener('click', () => {
      el.style.width = ''; el.style.height = '';
      save({ w: null, h: null }); last = '|';
      if (S.view === 'calendar') renderGrid();
      toast(gettext('Grid size reset to the default'), 'ok');
    });
  }
  /* The placed matches and runs of the selection that may be taken off the calendar. */
  const unplaceable = () => selection().filter((s) => (s.kind === 'match' || s.kind === 'run') && s.item.edit && s.item.day);
  /* One write per item, each checked against its own version, up to the first that is refused or
     cancelled; the page's data is read again once, after the last. */
  let unplacing = false;
  async function unplaceSelected() {
    const items = unplaceable();
    if (unplacing) return;
    unplacing = true;
    let done = 0, last = { ok: true, reload: false };
    try {
      for (const s of items) {
        last = await unplace(s.item, submit);
        if (!last.ok) break;
        done += 1;
      }
    } catch (err) { // the last write may have been saved: read the data again
      last = { ok: false, reload: true };
      toast(gettext('Could not reach the server, so it is not known whether the last item was unscheduled.'), 'bad');
    }
    const said = (text) => interpolate(text, { done, count: items.length }, true);
    if (last.ok && done > 1) toast(said(ngettext('%(done)s item is unscheduled.', '%(done)s items are unscheduled.', done)), 'ok');
    else if (done && last.cancelled) toast(said(gettext('%(done)s of %(count)s items are unscheduled. The others stay.')), 'ok');
    else if (done && !last.ok) $('[data-toast]').append(h('div', {}, said(gettext('%(done)s of %(count)s items were unscheduled before this one.'))));
    if (done || last.reload) await reload();
    unplacing = false; // only now: until the data is read again the selection still holds the items
  }

  function wire() {
    const showList = $('.cal2-shows [data-picklist]');
    if (showList) { showList.addEventListener('picklist:change', showFromList); showSummary(); }
    $$('[data-view-btn]').forEach((b) => b.addEventListener('click', () => { if (S.view === b.dataset.viewBtn) return; pushNav(); S.view = b.dataset.viewBtn; renderAll(); loadList(); }));
    $$('[data-level-btn]').forEach((b) => b.addEventListener('click', () => setLevel(b.dataset.levelBtn)));
    const toolsBtn = $('[data-tools-btn]'); // phones: the tools row folds behind this button
    if (toolsBtn) toolsBtn.addEventListener('click', () => {
      const open = toolsBtn.closest('.cal2-tools').classList.toggle('open');
      toolsBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    const daySelect = $('[data-day-select]');
    if (daySelect) daySelect.addEventListener('change', (e) => {
      const day = pickOf('[data-day-select]');
      if (e.target.type !== 'radio' || S.day === day) return;
      pushNav(); S.day = day; renderAll();
    });
    // Back and Forward: the page as that entry's URL says (a full load; the entries are the page's own).
    if (!EMBED && !RO) addEventListener('popstate', () => { location.reload(); });
    if (RO) {
      const list = $('[data-list-host]');
      const pick = (x) => { const li = x.target.closest('[data-item]'); if (li) openInfo(li.dataset.item, li); return li; };
      list.addEventListener('click', pick);
      list.addEventListener('keydown', (x) => { if ((x.key === 'Enter' || x.key === ' ') && pick(x)) x.preventDefault(); }); // not on "Try again"
      let t; addEventListener('resize', () => { clearTimeout(t); t = setTimeout(() => { if (S.view === 'calendar') renderGrid(); }, 150); });
      return;
    }
    const leagues = leagueList();
    if (leagues) leagues.addEventListener('picklist:change', leaguesFromList);
    $('[data-league-others]').addEventListener('change', leaguesFromList);
    const teamList = $('.cal2-teams [data-picklist]');
    if (teamList) teamList.addEventListener('picklist:change', (e) => {
      S.teams.clear(); e.detail.values.forEach((v) => S.teams.add(+v));
      filtered();
    });
    const rounds = roundList();
    if (rounds) rounds.addEventListener('picklist:change', roundsFromList);
    $('[data-hide-others]').addEventListener('change', (e) => { S.hideOthers = e.target.checked; filtered(); });
    const typeList = $('.cal2-fieldtypes [data-picklist]');
    if (typeList) typeList.addEventListener('picklist:change', (e) => {
      S.fieldTypes = new Set(e.detail.values);
      if (VENUE && S.col != null && !sliceTables().some((t) => t.id === S.col)) selectColumn(null);
      else filtered();
    });
    $('[data-clear-filters]').addEventListener('click', clearFilters);
    $$('[data-pub-chip]').forEach((b) => b.addEventListener('click', () => {
      const k = b.dataset.pubChip;
      S.pub.has(k) ? S.pub.delete(k) : S.pub.add(k);
      filtered();
    }));
    $('[data-select-all]').addEventListener('click', () => {
      if (allSelected()) S.sel.clear(); else selectable().forEach((k) => S.sel.add(k));
      refreshSel();
    });
    $('[data-select-area]').addEventListener('click', () => { if (S.paint) setPaint(false); setArea(!S.area); });
    const paintBtn = $('[data-paint-btn]');
    if (paintBtn) { // shown while the columns may be painted (renderAll): Show by changes that in place
      paintBtn.addEventListener('click', () => setPaint(!S.paint));
      $$('[data-hours-mode]').forEach((b) => b.addEventListener('click', () => {
        S.hoursMode = b.dataset.hoursMode;
        $$('[data-hours-mode]').forEach((x) => x.setAttribute('aria-pressed', x === b ? 'true' : 'false'));
      }));
      $('[data-hours-every]').addEventListener('change', (e) => { S.everyDay = e.target.checked; });
      $('[data-hours-zoom]').addEventListener('change', (e) => setZoom(e.target.checked));
      if (C.D.canPaint && new URLSearchParams(location.search).has('painting')) setPaint(true);
    }
    $('[data-shift-btn]').addEventListener('click', openShift);
    $('[data-shift-apply]').addEventListener('click', applyShift);
    $('[data-shift-cancel]').addEventListener('click', endShiftPreview);
    $('[data-shift-pull]').addEventListener('click', pullColliding);
    $('[data-unplace-btn]').addEventListener('click', unplaceSelected);
    const bySelect = $('[data-by-select]');
    if (bySelect) bySelect.addEventListener('change', (e) => {
      const by = pickOf('[data-by-select]');
      if (e.target.type !== 'radio' || by === (C.D.by || 'location')) return;
      const p = new URLSearchParams(location.search);
      for (const key of BY_KEYS.people) p.delete(key);
      if (by !== 'location') p.set('by', by);
      showBy(p);
    });
    root.addEventListener('submit', (e) => { // the People filters apply in place too
      const form = e.target.closest('[data-people-form]');
      if (!form) return;
      e.preventDefault();
      showBy(peopleQuery(form, e.submitter));
    });
    wireGridSize();
    // The bars above the grid (filter card, Open / Closed, selection, shift preview) are exactly as wide as the
    // grid: it ends at its last column on Fields & rooms and may be dragged narrower. The List view frees them.
    if (window.ResizeObserver) new ResizeObserver(() => {
      const w = host().hidden ? 0 : host().offsetWidth;
      if (w) root.style.setProperty('--gridw', w + 'px'); else root.style.removeProperty('--gridw');
    }).observe(host());
    // One drop-down open at a time; a click elsewhere closes it.
    const drops = $$('[data-drop]');
    drops.forEach((d) => d.addEventListener('toggle', () => { if (d.open) drops.forEach((o) => { if (o !== d) o.open = false; }); }));
    // The help popover hangs left from the info button; where that would leave the calendar's area it hangs right.
    const info = $('.cal2-info');
    if (info) info.addEventListener('toggle', () => {
      const box = $('.cal2-help', info);
      box.classList.remove('to-right');
      if (info.open && box.getBoundingClientRect().left < Math.max(8, root.getBoundingClientRect().left)) box.classList.add('to-right');
    });
    document.addEventListener('click', (e) => drops.forEach((d) => { if (d.open && !d.contains(e.target)) d.open = false; }));
    // Escape closes any drop-down and returns to its button.
    addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      const d = drops.find((x) => x.open);
      if (d) { d.open = false; d.querySelector('summary').focus(); }
    });
    const remBtn = $('[data-rem-btn]');
    if (remBtn) {
      remBtn.addEventListener('click', () => remToggle(!REM.open));
      $('[data-rem-close]').addEventListener('click', () => remToggle(false));
      $('[data-rem]').addEventListener('close', () => { REM.open = false; }); // Escape closes it too
      remBox().addEventListener('click', (e) => { if (e.target.closest('[data-reminder-add],[data-reminder-remove],[data-once-add],[data-once-remove]')) setTimeout(remPreview, 0); });
      remBox().addEventListener('input', remPreview); remBox().addEventListener('change', remPreview);
      $('[data-rem-inherit]').addEventListener('click', () => { const l = REM.data && REM.data.levels.find((x) => x.id === REM.level); remSetRows(l ? l.rows || [] : [], l ? l.at || [] : []); remRender(); });
      $$('[data-rem-do]').forEach((b) => b.addEventListener('click', () => remDo(b.dataset.remDo)));
    }
    root.addEventListener('change', (e) => {
      if (!e.target.matches('[data-row-select]')) return;
      const k = e.target.closest('[data-item]').dataset.item;
      e.target.checked ? S.sel.add(k) : S.sel.delete(k); refreshSel();
    });
    let t; addEventListener('resize', () => { clearTimeout(t); t = setTimeout(() => { if (S.view === 'calendar' && !S.drag) renderGrid(); }, 150); });
    addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (S.area) setArea(false);
      if (C.SHIFT && !document.querySelector('dialog[open]')) endShiftPreview();
    });
  }

  // For the other files of the calendar. Here, not at the end: the start below already calls
  // into them, and they call back (C.renderAll, C.unplaceable).
  Object.assign(C, {
    renderTray, setLevel, renderAll, clearFilters, unplaceable, loadList,
  });

  /* ---- the step 8 hook ---- */
  window.RCJCalendar = {
    addBulkAction(def) {
      bulk.push(def);
      const btn = h('button', { type: 'button', class: 'btn btn-sm', 'data-bulk': def.id, disabled: true }, def.label);
      btn.addEventListener('click', () => def.run(selection()));
      $('[data-bulk-actions]').append(' ', btn);
      refreshSel();
    },
    selection, reload, data: () => C.D, stage: STAGE, unplace,
    // Snapshot the same filters and columns as the grid when Print / Export opens.
    exportView: () => ({
      data: C.D, day: S.day, view: S.view, tables: sliceTables(), hhmm, itemState,
      leagues: C.D.leagues.filter((l) => chip('d:' + l.discipline) === 'show' && chip('l:' + l.id) === 'show'),
    }),
    /* The Add events screen's proposed layer (P-C16). */
    setProposed(items) { PROP.items = items.map((i) => Object.assign({ tables: [], level: 'ok', reasons: [] }, i)); if (S.view === 'calendar') renderGrid(); },
    proposed: () => PROP.items.map((i) => Object.assign({}, i)),
    showDay(date) { if (S.day !== 'tour' && date && C.D.days.some((d) => d.date === date)) { S.day = date; syncDaySelect(); renderAll(); } },
    /* The small calendar (mini_calendar.js): show {day, days?, from, to, tables, lane} (``days``:
       several days side by side); other days' data comes from the data endpoint first. */
    setWindow(w) {
      C.WIN = w; S.day = w.day;
      if (C.D.window && C.D.window !== winDays().join(',')) { reload(); return; }
      index(); renderAll();
    },
    /* The stage page's fixture cards start a drag of a match (placed or not) onto the grid. */
    dragMatch(e, key, el) {
      const m = C.MATCH[key];
      if (!m || !m.edit) { e.preventDefault(); return; }
      startDrag(e, { kind: 'match', obj: Object.assign({ day: null, start: null, table: null }, m), grab: 0, dur: m.dur, key }, el);
    },
    dragging: () => (S.drag && S.drag.kind === 'match' ? S.drag.obj : null),
    endDrag,
    match: (key) => C.MATCH[key] || null,
    setSelected(key, on) { on ? S.sel.add(key) : S.sel.delete(key); refreshSel(); },
    isSelected: (key) => S.sel.has(key),
    state: (key) => (C.MATCH[key] ? matchState(C.MATCH[key]) : null),
    /* The Fields & rooms page's panel: open a column (null: none) without the column event, and lay the grid out again after the panel changed its width. */
    selectColumn: (id) => selectColumn(id, true),
    /* The add page (locations/add.html): draw new columns ({id, name, ...}) after the existing ones of their group; null: none. */
    setProposedColumns(group, tables) { S.newCols = group ? { group, tables } : null; index(); renderAll(); },
    relayout: () => { if (S.view === 'calendar') renderGrid(); },
  };

  /* ---- the Publish button (step 8): publish, unpublish or the placeholders of the selection ---- */
  (function wirePublish() {
    // One Publish button, as big as the others in the bar; what to do opens from it as a small menu.
    const box = $('[data-calendar-publish]');
    if (!box) return;
    const go = $('[data-pub-open]', box), menu = $('[data-pub-menu]', box), pending = $('[data-pub-pending]', menu);
    const picked = () => selection().filter((s) => (s.kind === 'match' && s.item.edit) || (s.kind === 'event' && s.item.publishable));
    const open = (on) => { menu.hidden = !on; go.setAttribute('aria-expanded', on ? 'true' : 'false'); if (on) { const f = $('[role="menuitem"]:not([disabled])', menu); if (f) f.focus(); } };
    const sync = () => {
      const n = picked().length;
      go.replaceChildren(gettext('Publish'), ...(n ? [' ', h('span', { class: 'cal2-badge' }, String(n))] : []), ' ', h('span', { class: 'cal2-caret', 'aria-hidden': 'true' }, '\u25BE'));
      $$('[data-pub-verb]', menu).forEach((b) => { b.disabled = n === 0; });
      pending.disabled = !pendingKeys().length;
      // The placeholder settings only matter while a selected match still has an open side.
      const openSide = picked().some((s) => s.kind === 'match' && s.item.pending);
      $$('[data-pub-open-side]', menu).forEach((b) => { b.hidden = !openSide; });
    };
    root.addEventListener('rcj-calendar-selection', sync);
    go.addEventListener('click', (e) => { e.stopPropagation(); open(menu.hidden); });
    pending.addEventListener('click', () => { open(false); pendingKeys().forEach((k) => S.sel.add(k)); refreshSel(); go.focus(); });
    document.addEventListener('click', (e) => { if (!box.contains(e.target)) open(false); });
    box.addEventListener('keydown', (e) => {
      if (menu.hidden) return;
      if (e.key === 'Escape') { e.stopPropagation(); open(false); go.focus(); return; }
      // Arrow keys, Home and End move between the menu's items (disabled ones are skipped).
      const items = $$('[role="menuitem"]:not([disabled])', menu);
      if (!items.length || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault();
      const at = items.indexOf(document.activeElement);
      const next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1
        : (at + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
      items[next].focus();
    });
    // D-V1-15: publishing changes or taking matches back says which matches it replaces.
    const names = (list) => {
      const shown = list.slice(0, 8).map((s) => s.item.code || s.item.name).join(', ');
      return list.length > 8 ? fill(gettext('%(names)s and %(n)s more'), { names: shown, n: list.length - 8 }) : shown;
    };
    const warning = (action) => {
      const sel = picked(), live = sel.filter((s) => s.item.pub !== 'internal' && s.item.pub !== 'draft');
      if (action === 'unpublish' && live.length) {
        return fill(live.length === 1 ? gettext('Unpublish %(names)s? Teams and the public no longer see it and the published version is dropped.')
          : gettext('Unpublish %(names)s? Teams and the public no longer see them and the published version is dropped.'), { names: names(live) });
      }
      return '';
    };
    $$('[data-pub-verb]', menu).forEach((b) => b.addEventListener('click', () => {
      const selected = picked(), action = b.dataset.pubVerb;
      open(false);
      if (action === 'publish') { openPublishPopup(selected); return; }
      const ask = warning(action);
      const label = selected.length === 1 ? gettext('Unpublish it') : gettext('Unpublish them');
      if (ask && window.rcjConfirm) window.rcjConfirm(ask, () => run(action, selected), label, { anchor: go }); else run(action, selected);
    }));
    /* MAIL-C a: the pop-up on top of the calendar. What starts too soon for the batching window
       is listed red with a slice of the tables around it; three buttons say who is told, when. */
    async function openPublishPopup(sel) {
      if (!sel.length) return;
      let info;
      try {
        const q = await fetch(C.D.urls.publishPreview + '?items=' + sel.map((x) => x.key).join(','), { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        const r = { status: q.status, json: await q.json().catch(() => ({})) };
        if (!(r.status === 200 && r.json.ok)) { toast((r.json.errors && r.json.errors.join(' ')) || r.json.error || gettext('That did not work.'), 'bad'); return; }
        info = r.json;
      } catch (err) { toast(gettext('Could not reach the server. Nothing was changed; try again.'), 'bad'); return; }
      if (!info.items.length) { toast(gettext('Nothing to publish: the selected items are published and unchanged.'), 'ok'); return; }
      // PB-01: an item without a location is a warning, never a refusal.
      const noPlace = info.items.map((i) => i.no_location).filter(Boolean);
      if (noPlace.length && !(await ask(noPlace, { button: gettext('Publish without location') })).ok) return;
      const dlg = $('#cal2-publish');
      const urgent = info.items.filter((i) => i.urgent), others = info.items.filter((i) => !i.urgent);
      $('[data-pub-title]').textContent = fill(ngettext('Publish %(n)s item', 'Publish %(n)s items', info.items.length), { n: info.items.length });
      $('[data-pub-warning]').hidden = !urgent.length;
      // A match is named with its matchup as the public will see it once published (PB-018).
      const named = (i) => i.code + (i.public ? ' (' + i.public + ')' : '');
      $('[data-pub-urgent]').replaceChildren(...urgent.map((i) => h('li', {},
        fill(gettext('%(item)s and starts in %(minutes)s minutes, within your %(warning)s-minute warning time.'),
          { item: named(i) + ' ' + i.what + (i.start ? ' (' + i.start + ')' : ''), minutes: i.minutes, warning: info.warning_minutes }))));
      $('[data-pub-others]').replaceChildren(...others.map((i) => h('li', {}, named(i) + ' ' + i.what + '.')));
      $('[data-pub-note]').textContent = urgent.length
        ? gettext('Waiting for batching holds the notice until the end of the batching window, which may be after these start.')
        : gettext('Teams and followers are told in one notice per person once the batching window ends, unless you choose otherwise.');
      if (info.notify) {
        const { addresses, teams, staff } = info.notify;
        const who = [fill(ngettext('%(n)s team', '%(n)s teams', teams), { n: teams })];
        if (staff) who.push(fill(ngettext('%(n)s running it', '%(n)s running them', staff), { n: staff }));
        $('[data-pub-note]').textContent += ' ' + fill(ngettext('This notifies about %(n)s address (%(who)s).', 'This notifies about %(n)s addresses (%(who)s).', addresses), { n: addresses, who: who.join(', ') });
      }
      drawPublishSlice(urgent.length ? urgent : info.items.slice(0, 1), $('[data-pub-slice]'));
      const close = (notice) => { dlg.close(); if (notice) run('publish', sel, notice); };
      $$('[data-pub-notice]', dlg).forEach((btn) => { btn.onclick = () => close(btn.dataset.pubNotice); });
      $('[data-pub-cancel]').onclick = () => close(null);
      dlg.oncancel = (e) => { e.preventDefault(); close(null); };
      dlg.showModal();
      $('[data-pub-notice="batch"]').focus();
    }
    /* A slice of the tables the highlighted matches are on, an hour either side. */
    function drawPublishSlice(hot, box) {
      const ms = hot.filter((i) => i.kind !== 'event').map((i) => C.MATCH['match:' + i.id]).filter((m) => m && m.table != null);
      box.replaceChildren();
      box.hidden = !ms.length;
      if (!ms.length) return;
      const day = ms[0].day, from = Math.max(0, Math.min(...ms.map((m) => m.start)) - 60), to = Math.max(...ms.map((m) => m.start + m.dur)) + 60;
      const tables = [...new Set(ms.map((m) => m.table))];
      const hotIds = new Set(ms.map((m) => m.id));
      const span = Math.max(to - from, 60);
      for (const t of tables) {
        const row = h('div', { class: 'cal2-pubrow' }, h('span', { class: 'cal2-pubname' }, (C.TBL[t] && C.TBL[t].name) || gettext('Field')));
        const track = h('div', { class: 'cal2-pubtrack', role: 'img', 'aria-label': fill(gettext('Matches on this field from %(start)s to %(end)s'), { start: hhmm(from), end: hhmm(to) }) });
        for (const m of Object.values(C.MATCH)) {
          if (m.table !== t || m.day !== day || m.start + m.dur <= from || m.start >= to) continue;
          track.append(h('div', { class: 'cal2-pubm' + (hotIds.has(m.id) ? ' hot' : ''), title: m.code + ' ' + hhmm(m.start),
            style: 'left:' + ((m.start - from) / span * 100) + '%;width:' + (m.dur / span * 100) + '%' }, m.code.split(':').pop()));
        }
        row.append(track); box.append(row);
      }
      box.append(h('div', { class: 'cal2-small cal2-muted' }, fill(gettext('%(start)s to %(end)s, the highlighted matches are the ones being published.'), { start: hhmm(from), end: hhmm(to) })));
    }
    const run = async (action, selected, notice) => {
      const items = selected.map((s) => ({ kind: s.kind, id: s.id }));
      if (!items.length) return;
      go.disabled = true;
      try {
        const r = await post(C.D.urls.publish, Object.assign({ verb: action, items, tokens: Object.fromEntries(selected.map((s) => [s.key, s.item.token])) }, notice ? { notice } : {}));
        if (r.status === 200 && r.json.ok) { toast(r.json.message || gettext('Saved'), 'ok'); await reload(); }
        else toast((r.json.errors && r.json.errors.join(' ')) || r.json.error || gettext('That did not work.'), 'bad');
      } catch (err) {
        // A dropped connection must not leave the button dead.
        toast(gettext('Could not reach the server. Nothing was changed; try again.'), 'bad');
      } finally {
        go.disabled = false; // sync() never enables it: it only sets the label and the menu
        sync();
      }
    };
    sync();
    // calendar/?publish=event:3,match:7 (the old publish page, the event form's status line)
    // opens the pop-up with those items selected.
    const want = (new URLSearchParams(location.search).get('publish') || '').split(',').filter((k) => /^(match|event):\d+$/.test(k));
    if (want.length) {
      for (const k of want) S.sel.add(k);
      refreshSel(); sync();
      if (picked().length) openPublishPopup(picked());
    }
  })();

  /* ---- the match panel (SSC-065, CA-057; calendar/_match_panel.html): one selected match's
     Important value and Schedule automatically. Its time and field change by moving it. The
     conflicts of Schedule automatically show in the panel's notice, "Schedule it anyway" inside. ---- */
  (function wireMatchPanel() {
    const box = $('[data-match-panel]');
    if (!box || WINDOW || RO) return;
    const notice = $('[data-mp-notice]', box), auto = $('[data-mp-auto]', box), anyway = $('[data-mp-anyway]', box), length = $('[data-mp-length]', box);
    // The match shown; the confirmation the notice offers, for the match and version it was asked for.
    let shown = null, pending = null;
    const current = () => {
      const s = selection();
      return s.length === 1 && s[0].kind === 'match' && s[0].item.edit && s[0].item.importance != null ? s[0].item : null;
    };
    const hideNotice = () => { notice.hidden = true; pending = null; };
    function sync() {
      const m = current();
      box.hidden = !m;
      // A notice answers for one match at one version: another match, or this one changed, drops it.
      if (!m || (pending && (pending.id !== m.id || pending.version !== m.version))) hideNotice();
      shown = m;
      if (!m) return;
      $('[data-mp-title]', box).textContent = m.code + ' · ' + teamsText(m);
      const day = m.day && (C.D.days.find((d) => d.date === m.day) || { full: m.day }).full;
      $('[data-mp-where]', box).textContent = m.day
        ? day + ', ' + hhmm(m.start) + '–' + hhmm(m.start + m.dur) + ' · ' + fieldName(m.table)
        : gettext('Not on the calendar yet: drag it from Matches without a time onto a field and a time.');
      pickSet('[data-mp-importance]', m.importance);
      auto.hidden = !m.auto;
      // Its stored length; empty follows the league's slot (shown as the placeholder). A match
      // without a time gets one by being placed first.
      length.value = m.ownLength ? m.dur : '';
      length.placeholder = String((C.LG[m.league] || {}).slot || '');
      length.disabled = !m.day;
    }
    $('[data-mp-importance]', box).addEventListener('change', async (e) => {
      const value = pickOf('[data-mp-importance]');
      if (e.target.type !== 'radio' || !shown || value === shown.importance) return;
      if (!(await write(C.D.urls.importance, { match: shown.id, version: shown.version, importance: value })) && shown) pickSet('[data-mp-importance]', shown.importance);
    });
    length.addEventListener('change', async () => {
      const m = shown;
      if (!m || !m.day) return;
      const raw = length.value.trim(), minutes = Number(raw);
      if (raw && (!Number.isInteger(minutes) || minutes < 5 || minutes > 1440 || minutes % 5)) {
        toast(gettext('Give the length in 5-minute steps, for example 40 or 60.'), 'bad');
        length.value = m.ownLength ? m.dur : '';
        return;
      }
      if (raw ? m.ownLength && minutes === m.dur : !m.ownLength) return;
      const ok = await write(C.D.urls.move, { match: m.id, version: m.version, start: m.day + 'T' + hhmm(m.start), table: m.table,
        faded: matchState(m) === 'grey', stage: STAGE, length: raw ? minutes : 'league' });
      if (!ok && shown) length.value = shown.ownLength ? shown.dur : '';
    });
    async function schedule(confirm) {
      if (!shown) return;
      const asked = { id: shown.id, version: shown.version };
      hideNotice(); auto.disabled = true;
      try {
        const r = await post(C.D.urls.resolve, { match: asked.id, version: asked.version, confirm: confirm ? { kinds: confirm.kinds, strong: confirm.strong } : {} });
        const j = r.json;
        if (r.status === 200 && j.ok) { toast(j.message || gettext('Saved'), 'ok'); await reload(); return; }
        if (r.status === 409 && j.needs_confirm) {
          // The selection moved on while it asked: the question no longer fits what the panel shows.
          if (!shown || shown.id !== asked.id || shown.version !== asked.version) return;
          pending = { ...asked, kinds: j.kinds || [], strong: !!j.strong };
          notice.classList.toggle('alert-danger', pending.strong); notice.classList.toggle('alert-warning', !pending.strong);
          anyway.classList.toggle('btn-danger', pending.strong); anyway.classList.toggle('btn-primary', !pending.strong);
          $('[data-mp-notice-title]', box).textContent = pending.strong ? gettext('This needs a stronger confirmation') : gettext('This needs your confirmation');
          $('[data-mp-lines]', box).replaceChildren(...(j.warnings || []).map((t) => h('li', {}, t)));
          notice.hidden = false; anyway.focus();
          return;
        }
        if (r.status === 423 || j.reason === 'archived') { toast(ARCHIVED, 'bad'); await reload(); return; }
        toast(j.message || (j.errors && j.errors.join(' ')) || j.error || gettext('That did not work.'), 'bad');
        if (j.stale) await reload();
      } catch (err) {
        toast(gettext('Could not reach the server. Nothing was changed; try again.'), 'bad');
      } finally { auto.disabled = false; }
    }
    auto.addEventListener('click', () => schedule());
    anyway.addEventListener('click', () => { if (pending && shown && pending.id === shown.id && pending.version === shown.version) schedule(pending); });
    $('[data-mp-cancel]', box).addEventListener('click', hideNotice);
    root.addEventListener('rcj-calendar-selection', sync);
  })();

  // ?select=match:<id> (a match's Schedule link, soccer.views.schedule.schedule_url): that match
  // selected, its day shown and scrolled into view; the match panel opens with it.
  const FOCUS = !WINDOW && !RO && STAGE == null ? new URLSearchParams(location.search).get('select') : null;
  if (FOCUS && C.MATCH[FOCUS]) {
    const m = C.MATCH[FOCUS];
    S.sel.add(FOCUS); S.anchor = FOCUS;
    if (m.day && S.day !== 'tour' && C.D.days.some((d) => d.date === m.day)) { S.day = m.day; syncDaySelect(); }
    if (S.level === 'blocks') S.level = 'every';
  }

  if (WINDOW) {
    let t; addEventListener('resize', () => { clearTimeout(t); t = setTimeout(() => { if (!S.drag) renderGrid(); }, 150); });
  } else {
    wire();
    applySlice();
    const sliceBtn = $('[data-slice-btn]');
    if (sliceBtn) {
      sliceBtn.addEventListener('click', () => {
        S.full = !S.full;
        try { localStorage.setItem(sliceKey, S.full ? '1' : '0'); } catch (e) { /* the choice just is not remembered */ }
        applySlice(); renderAll();
      });
    }
    if (SLICE.paint && C.D.canPaint && $('[data-paint-btn]')) setPaint(true);
  }
  if (RO) {
    if (matchMedia('(max-width: 600px)').matches) S.view = 'list'; // a phone: the day as a list
    let loaded = false;
    root.addEventListener('rcj-calendar-reload', (e) => {
      loaded = loaded || e.detail.ok;
      $('[data-export-open]').disabled = !loaded;
      const note = $('[data-ro-note]');
      note.textContent = !loaded ? gettext('The calendar could not be loaded. Reload the page to try again.')
        : !C.D.matches.length && !C.D.events.length ? gettext('Nothing is published yet.') : '';
      note.hidden = !note.textContent;
    });
    reload();
  } else if (!(REVIEW && review(REVIEW.focus))) {
    renderAll();
    const el = FOCUS && C.MATCH[FOCUS] && ($('[data-key="' + FOCUS + '"]') || $('[data-item="' + FOCUS + '"]'));
    if (el) el.scrollIntoView({ block: 'center', inline: 'center' });
  }

  delete window.RCJCalendarParts; // every file holds C by now: pages use window.RCJCalendar
})();
