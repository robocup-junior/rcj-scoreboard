/* The tournament calendar: days by tables, an Events lane, league and team filters (pick lists),
 * drag and drop, group blocks, selection and a list view. Vanilla JS, no libraries.
 *
 * The page gives it one JSON dataset (#cal-data, see core/calendar/page.py) and the first state
 * (#cal-state). Every write is a POST to a server endpoint (core/views/calendar_*_api.py), which
 * runs the schedule checks, the archive lock and the audit log; this file only asks, shows what
 * the server says (amber, red, swap) and sends the confirmation back. The filter rules mirror
 * core/calendar/filters.py: keep the two in step.
 *
 * Step 8 hook: publishing actions register with window.RCJCalendar.addBulkAction({id, label,
 * enabled(selection), run(selection)}); selection is a list of {key, kind, id, item}. They show
 * in [data-bulk-actions] and run on the current selection, matches and events alike.
 */
(() => {
  'use strict';
  const root = document.getElementById('cal-app');
  if (!root) return;
  const $ = (s, r = root) => r.querySelector(s);
  const $$ = (s, r = root) => [...r.querySelectorAll(s)];
  const STAGE = root.dataset.stage ? +root.dataset.stage : null; // an embed on a stage page
  // An embed (a stage page, a league page: data-league-page) leaves the page's URL and history alone.
  const EMBED = STAGE != null || !!root.dataset.leaguePage;
  // The Fields & rooms page: location columns and venue-wide items only, a Show filter by group,
  // clickable column headers (the page's panel listens to "rcj-calendar-column"), and Hours painted
  // straight on the open column.
  const VENUE = !!root.dataset.venue;
  // A sport's sidebar entry (?sport=): its fields plus the shared rooms and other locations.
  const SHOW_GROUPS = { soccer: ['soccer', 'room', 'other'], rescue: ['rescue', 'room', 'other'], onstage: ['room', 'other'], rooms: ['room', 'other'] };
  // The small calendar (calendar/_mini.html, mini_calendar.js): one day, a window of hours and a
  // few columns ({day, from, to, tables, lane}, set by setWindow), the same cards, nothing to
  // select or drag but the page's own item (the proposed layer). HIDE: that item's real card.
  const WINDOW = !!root.dataset.window;
  const HIDE = root.dataset.hideItem || '';
  // The read-only calendar (calendar/_readonly.html, core.calendar.public): the public's and a
  // team's. Its items come from the data endpoint; nothing selects, drags or opens a page, a
  // click or Enter opens the item's pop-up (openInfo).
  const RO = !!root.dataset.readonly;
  const PXM_BASE = root.dataset.compact ? 1.1 : 1.5; // pixels per minute
  let PXM = PXM_BASE; // Hours mode can zoom in 3 times
  const CSRF = root.dataset.csrf;
  let D = JSON.parse(document.getElementById('cal-data').textContent);
  const INIT = JSON.parse(document.getElementById('cal-state').textContent);
  /* The publish state in words (V8-16): the colour or pattern alone is not enough. The page gives
     core.publish.state.STATE_LABELS ({% publish_words %}); a match's never-published state is
     'internal'. Published and unchanged, what every read-only calendar shows, goes without saying. */
  const PUB_LABELS = JSON.parse(document.getElementById('publish-words').textContent);
  const PUB_WORDS = { draft: PUB_LABELS.draft.toLowerCase(), internal: PUB_LABELS.draft.toLowerCase(), changed: PUB_LABELS.changed.toLowerCase() };
  let WIN = WINDOW ? INIT.window : null;

  const S = {
    view: INIT.view, level: INIT.level, day: INIT.day,
    chips: Object.assign({}, INIT.chips), teams: new Set(INIT.teams), hideOthers: !!INIT.hideOthers, pub: new Set(INIT.pub || []),
    fieldTypes: new Set(INIT.fieldTypes || []), // the Field types filter: type codes; empty: every location
    sel: new Set(), area: false, paint: false, hoursMode: 'available', everyDay: false, zoom: false, drag: null,
    show: SHOW_GROUPS[INIT.show] ? INIT.show : '', col: null,
    // The Show pick list (?show=): "soccer:<league>" / "rescue:<league>" (the fields serving it),
    // "rooms", "other". Empty: every location. newCols: the add page's new columns ({group, tables}).
    picks: new Set(INIT.showPicks || []), // checked by the server (core.views.locations.show_list)
    newCols: null,
    rounds: new Set(), // the tray's Rounds pick list: the groupKeys picked (none: every round)
  };
  const ORDER = { show: 0, grey: 1, hide: 2 };
  // "Review on the calendar" (the publish bar, core/publish/bar.py): ?review=1 switched the
  // published chips on (the server read it too); ?focus= names the most urgent item. Read before
  // the first syncUrl rewrites the address.
  const QS = new URLSearchParams(location.search);
  const REVIEW = STAGE == null && !VENUE && !WINDOW && !RO && QS.has('review') ? { focus: QS.get('focus') || '' } : null;
  let FLASH = new Set(); // the keys blinking after "Review on the calendar"
  const bulk = [];

  const pad = (n) => String(n).padStart(2, '0');
  const hhmm = (m) => pad(Math.floor(m / 60)) + ':' + pad(m % 60);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  function h(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const k in attrs || {}) {
      const v = attrs[k];
      if (v == null || v === false) continue;
      if (k === 'class') e.className = v;
      else if (k === 'style') e.style.cssText = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? '' : v);
    }
    for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(c));
    return e;
  }

  /* ---- data indexes ---- */
  let LG, TEAM, TBL, MATCH, EVENT;
  const byId = (rows) => Object.fromEntries(rows.map((r) => [r.id, r]));
  function index() {
    // Show by People/Team draws copies of the items; selecting, the list, publishing, tokens and
    // the filters work on the real ones (D.base).
    LG = byId(D.leagues); TEAM = byId(D.teams); TBL = byId(D.tables.concat(S.newCols ? S.newCols.tables : [])); EVENT = byId(D.events.concat(realEvents()));
    MATCH = {};
    for (const m of realMatches()) MATCH[m.kind + ':' + m.id] = m;
    if (WIN) { D.from = WIN.from; D.to = WIN.to; } // the small calendar draws its window only
  }
  function realMatches() { return D.base ? D.base.matches : D.matches.concat(D.unplaced || []); }
  function realEvents() { return D.base ? D.base.events : D.events; }
  // A location's name; by Team or People the columns are not locations, the real ones are in D.base.
  function fieldName(id) {
    const t = (D.base && D.base.tables ? D.base.tables : D.tables).find((x) => x.id === id);
    return t ? t.name : '';
  }
  index();
  const mkey = (m) => m.kind + ':' + m.id;
  // The date ``n`` days after the date ``iso`` ("YYYY-MM-DD").
  const plusDays = (iso, n) => { const d = new Date(iso + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
  const realKey = (m) => m.copyOf || mkey(m); // a copy (People/Team view) stands for its real item
  const hue = (m) => (LG[m.league] ? LG[m.league].hue : 0);

  /* ---- filters: shown / greyed / hidden ---- */
  const worst = (list) => list.reduce((a, b) => (ORDER[b] > ORDER[a] ? b : a), 'show');
  const best = (list) => list.reduce((a, b) => (ORDER[b] < ORDER[a] ? b : a), 'hide');
  const chip = (key) => S.chips[key] || 'show';
  function stateOf(disc, lg, teamIds) {
    const s = [chip('d:' + disc), chip('l:' + lg)];
    if (S.teams.size && !teamIds.some((t) => S.teams.has(t))) s.push(S.hideOthers ? 'hide' : 'grey');
    return worst(s);
  }
  /* The published chips (core/calendar/filters.py PUB_CHIPS): with any on, an item whose publish
     state is in none of them is greyed; a run has no publish state. */
  const PUB_CHIPS = { not: ['internal', 'draft'], published: ['published'], changed: ['changed'] };
  const pubState = (it) => (!S.pub.size || [...S.pub].some((k) => PUB_CHIPS[k].includes(it.pub)) ? 'show' : 'grey');
  /* In an embed on a stage page, what is not that stage's own is faded (state 'grey'). A copy of
     a calendar item in a person's or team's column (kind 'item') follows the item's scope. */
  const matchState = (m) => (HIDE && HIDE === mkey(m) ? 'hide' : m.scope ? eventState(m) : fieldState(m) === 'hide' ? 'hide'
    : worst([pubState(m), !LG[m.league] ? 'show'
    : STAGE != null && m.stage !== STAGE ? 'grey'
    : stateOf(LG[m.league].discipline, m.league, [m.homeTeam, m.awayTeam].filter(Boolean))]));
  /* The Field types filter (core.calendar.filters.field_state): hidden when none of the item's
     locations has a picked type; one without a location stays, a room has no type. A copy in a
     person's or team's column is judged as the item it shows. */
  function fieldState(it) {
    if (!S.fieldTypes.size) return 'show';
    const k = it.copyOf;
    const real = (k && (k.startsWith('event:') ? EVENT[k.slice(6)] : MATCH[k])) || it;
    const ids = (real.locations || [real.table]).filter((id) => id != null);
    return !ids.length || ids.some((id) => S.fieldTypes.has(D.locationTypes[id])) ? 'show' : 'hide';
  }
  function covered(scope) {
    return D.teams.filter((t) => scope.teams.includes(t.id) || scope.leagues.includes(t.league) ||
      scope.disciplines.includes(LG[t.league].discipline));
  }
  function eventState(e) {
    if (HIDE && HIDE === 'event:' + e.id) return 'hide'; // the page draws it as the proposed item
    if (fieldState(e) === 'hide') return 'hide';
    return worst([pubState(e), scopeState(e)]);
  }
  function scopeState(e) { // the event under the league and team filters
    const sc = e.scope;
    if (sc.kind === 'competition') return 'show';
    const teams = covered(sc);
    if (teams.length) return best(teams.map((t) => stateOf(LG[t.league].discipline, t.league, [t.id])));
    const found = sc.leagues.filter((id) => LG[id]).map((id) => stateOf(LG[id].discipline, id, []))
      .concat(sc.disciplines.map((d) => stateOf(d, null, [])));
    return found.length ? best(found) : 'show';
  }
  const itemState = (it) => (it.scope ? eventState(it) : matchState(it));
  function selLeague() {
    const shown = D.leagues.filter((l) => worst([chip('d:' + l.discipline), chip('l:' + l.id)]) === 'show');
    return shown.length === 1 ? shown[0] : null;
  }
  // A league's grid on a day it has a start (its own, the tournament's, or its first field
  // opening). A day with none has nothing to start from: the plain 15-minute grid, not a guess.
  const gridFor = (league, day) => (league && league.anchors[day] != null
    ? { step: league.slot, anchor: league.anchors[day] }
    : { step: 15, anchor: 0 });
  const snap = (t, g) => g.anchor + Math.round((t - g.anchor) / g.step) * g.step;
  // A run keeps its own minute: runs of a round are back to back off any league grid (9:12, 9:24),
  // so a drag moves it in 5-minute steps from where it is and never snaps it onto a neighbour.
  const moveGrid = (m, day) => (m.kind === 'run' ? { step: 5, anchor: m.start ?? 0 } : gridFor(LG[m.league], day));

  /* ---- state in the URL ---- */
  /* The query keys the server reads for Show by (core/views/calendar.py show_by). */
  const BY_KEYS = { people: ['by', 'mode', 'league', 'experience', 'q', 'referee'], team: ['by'] };
  function syncUrl() {
    if (EMBED || WINDOW || RO) return; // an embed keeps its state to itself; the page owns the URL
    const p = new URLSearchParams();
    const current = new URLSearchParams(location.search);
    for (const key of BY_KEYS[D.by] || []) {
      for (const value of current.getAll(key)) p.append(key, value);
    }
    p.set('view', S.view);
    if (S.level === 'blocks') p.set('detail', 'blocks');
    p.set('day', S.day); // always: without it the page opens on one day
    const hide = Object.keys(S.chips).filter((k) => S.chips[k] === 'hide');
    const grey = Object.keys(S.chips).filter((k) => S.chips[k] === 'grey');
    if (hide.length) p.set('hide', hide.join(','));
    if (grey.length) p.set('grey', grey.join(','));
    [...S.teams].forEach((t) => p.append('team', t));
    if (S.pub.size) p.set('pub', [...S.pub].join(','));
    if (S.hideOthers) p.set('others', 'hide');
    if (S.fieldTypes.size) p.set('field_type', [...S.fieldTypes].join(','));
    if (VENUE && S.show) p.set('sport', S.show);
    if (VENUE && S.picks.size) p.set('show', [...S.picks].join(','));
    if (VENUE && S.col != null) p.set('location', S.col);
    try { history.replaceState(null, '', location.pathname + '?' + p.toString()); } catch (e) { /* ignore */ }
  }

  /* ---- toast and confirmation ---- */
  let toastTimer;
  function toast(msg, type, undo) { // `undo`: a function; the toast then offers "Undo" and stays longer
    const t = $('[data-toast]');
    (root.querySelector('dialog[open]') || root).append(t); // inside an open modal, or it sits under the backdrop
    t.textContent = msg; t.className = 'cal2-toast ' + (type || 'ok'); t.hidden = false;
    if (undo) {
      const b = h('button', { type: 'button', class: 'btn btn-sm cal2-undo' }, 'Undo');
      b.addEventListener('click', () => { t.hidden = true; undo(); });
      t.append(' \u00b7 ', b);
    }
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, undo ? 15000 : type === 'bad' ? 6000 : 2500);
  }
  function showLatest() {
    const t = $('[data-toast]');
    t.append(' ', h('a', { href: location.href, target: '_blank', rel: 'noopener', class: 'alert-link' }, 'Open latest version in a new tab'));
  }
  /* Every question goes through the one dialog (rcj.dialog, static/js/rcj.js). This keeps the
     calendar's call shape: ask(lines, {title, button, cancel, strong, neutral, silence, published,
     tick, select}) -> {ok, silence, published, value, tick}. */
  function ask(lines, o) {
    const ticks = [];
    if (o.published) ticks.push({ key: 'published', required: true, label: 'Yes, ' + (o.published === 1 ? 'this one is' : 'these ' + o.published + ' are') + " published; " + (o.published === 1 ? 'it becomes' : 'they become') + ` '${PUB_WORDS.changed}' and the teams are told at Publish` });
    if (o.tick) ticks.push({ key: 'tick', label: o.tick.label });
    const opts = {
      title: o.title, action: o.button, cancel: o.cancel, danger: !!o.strong, frame: root, ticks,
      select: o.select ? { label: o.select.label, options: o.select.options } : null,
      tone: o.strong ? 'red' : o.neutral ? 'info' : 'amber',
    };
    // "Don't warn about this for 5 minutes" is per kind: the neutral swap question is its own kind.
    if (o.silence) opts.warnings = lines.map((text) => ({ kind: o.silence, level: 'amber', text })); else opts.lines = lines;
    return rcj.dialog.ask(opts).then((r) => ({ ok: r.ok, silence: r.suppress.length > 0, published: !!r.ticks.published, value: r.value, tick: !!r.ticks.tick }));
  }
  async function post(url, body) {
    // Tokens come from the displayed dataset, including bulk field moves and Publish.
    const tokens = {};
    realMatches().forEach((m) => { tokens[m.kind + ':' + m.id] = m.token; });
    realEvents().forEach((e) => { tokens['event:' + e.id] = e.token; });
    body = Object.assign({}, body, { tokens: body.tokens || tokens });
    const r = await fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF, Accept: 'application/json' },
      body: JSON.stringify(body),
    });
    let json = {};
    try { json = await r.json(); } catch (e) { json = { error: 'The server answered ' + r.status + '.' }; }
    return { status: r.status, json };
  }
  const ARCHIVED = 'This tournament has been archived, so the calendar is read-only now. Nothing was changed.';
  /* Send a write; answer 409 "needs_confirm" with the dialog, then send it again confirmed. */
  async function write(url, payload) {
    let confirm = {};
    for (let round = 0; round < 6; round++) {
      const r = await post(url, Object.assign({}, payload, { confirm }));
      if (r.status === 200 && r.json.ok) { toast(r.json.message || 'Saved', 'ok'); await reload(); return true; }
      const j = r.json;
      if (r.status === 409 && j.needs_confirm) {
        const quiet = j.swap && !j.strong && !j.faded && j.warnings.length === 1 && rcj.dialog.isSuppressed('swap');
        let ok = quiet;
        if (!quiet) {
          const neutral = j.swap && !j.strong && !j.faded && j.warnings.length === 1;
          const res = await ask(j.warnings, {
            strong: j.strong, neutral, silence: neutral ? 'swap' : null,
            title: j.strong ? 'Needs confirmation' : j.swap ? 'Swap these matches?' : j.referees ? 'Remove the referees?' : 'Schedule it anyway?',
            button: j.swap && neutral ? 'Swap' : j.swap && !j.strong ? 'Swap anyway' : j.strong ? (j.referees != null ? 'Unschedule anyway' : 'Schedule it anyway') : j.referees ? 'Unschedule and remove referees' : 'Schedule it anyway',
          });
          ok = res.ok;
        }
        if (!ok) return false;
        confirm = {
          kinds: j.kinds || [], strong: !!j.strong, accepted: j.accepted || [], faded: !!j.faded, swap: !!j.swap,
          referees: j.referees != null ? j.referees : confirm.referees, leagues: !!j.leagues || !!confirm.leagues, overlaps: !!j.overlaps || !!confirm.overlaps,
        };
        continue;
      }
      if (r.status === 423 || j.reason === 'archived') {
        toast(ARCHIVED, 'bad');
        await reload();
        return false;
      }
      toast(j.message || (j.errors && j.errors.join(' ')) || j.error || 'That did not work.', 'bad');
      if (j.stale) { showLatest(); await reload(); }
      return false;
    }
    return false;
  }
  /* The page's data again, from the data endpoint with the page's query (Show by, its filters)
     or with ``query`` (an in-place change of Show by: the URL follows only once it arrived, with
     ``push`` a new history entry). Answers true when the data came, false when it did not, and
     null for an answer overtaken by a newer request (ignored). */
  let reloads = 0;
  // The clash notices above the Calendar page ({% clash_notices %}): filled again with the data.
  // A stage page's embed leaves them to its page (stage_fixtures.js: that stage's notices only).
  const NOTICES = STAGE == null && !WINDOW ? document.querySelector('[data-clash-host]') : null;
  async function reload(query = null, push = false) {
    const mine = ++reloads;
    // The small calendar asks for its days' cut (core.calendar.page.window_only).
    const q = query || (WINDOW ? new URLSearchParams({ window: winDays().join(',') }) : new URLSearchParams(location.search));
    let ok = false, fresh = null;
    try {
      const url = new URL(D.urls.data, location.href);
      q.forEach((v, k) => url.searchParams.append(k, v));
      url.searchParams.set('next', location.pathname + '?' + q.toString());
      if (NOTICES) url.searchParams.set('notices', '1');
      const r = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (r.status === 401) { rcj.api.signIn(await r.json()); return null; }
      // Any other HTML answer (a proxy's page) is a failure too.
      if (r.ok && (r.headers.get('Content-Type') || '').includes('json')) { fresh = await r.json(); ok = true; }
    } catch (e) { /* keep what we have */ }
    if (mine !== reloads) return null;
    if (ok) {
      D = fresh;
      if (query && !WINDOW && !RO) {
        try { history[push ? 'pushState' : 'replaceState'](null, '', location.pathname + '?' + query.toString()); } catch (e) { /* ignore */ }
      }
      const list = $('[data-list-host]');
      if (list && typeof D.list_html === 'string') list.innerHTML = D.list_html;
      const bar = $('[data-by-bar]');
      if (bar && typeof D.by_html === 'string') {
        bar.innerHTML = D.by_html;
        if (window.RCJPickList) window.RCJPickList.init(bar);
      }
      // The days change with what is on them (a day outside the tournament dates comes and goes).
      const days = $('[data-day-select]');
      if (days && typeof D.day_html === 'string') {
        days.innerHTML = D.day_html;
        if (window.RCJPickList) window.RCJPickList.init(days);
      }
      if (NOTICES && typeof D.notices_html === 'string') NOTICES.innerHTML = D.notices_html;
    }
    if (SHIFT) endShiftPreview(); // its items may have changed: preview it again
    index();
    if (ok && !WINDOW && S.day !== 'tour' && !D.days.some((d) => d.date === S.day)) {
      // The shown day went (an outside day with nothing left on it): the selected match's day, else the first.
      const known = (day) => D.days.some((d) => d.date === day);
      const moved = [...S.sel].map((k) => MATCH[k]).find((m) => m && known(m.day));
      S.day = moved ? moved.day : D.days.length ? D.days[0].date : 'tour';
    }
    if (ok) syncDaySelect();
    for (const k of [...S.sel]) if (!MATCH[k] && !(k.startsWith('event:') && EVENT[k.slice(6)])) S.sel.delete(k);
    renderAll();
    root.dispatchEvent(new CustomEvent('rcj-calendar-reload', { detail: { data: D } }));
    return ok;
  }

  /* ---- geometry ---- */
  // Day and Show by are single pick lists inside [data-day-select] / [data-by-select].
  const pickOf = (sel) => { const b = $(sel + ' input[type=radio]:checked'); return b ? b.value : ''; };
  const pickSet = (sel, v) => {
    const list = $(sel + ' [data-picklist]');
    if (!list) return;
    if (list.picklist) list.picklist.set([v]);
    else list.querySelectorAll('input[type=radio]').forEach((b) => { b.checked = b.value === v; });
  };
  const syncDaySelect = () => pickSet('[data-day-select]', S.day);
  const winDays = () => (WIN && WIN.days ? WIN.days : [S.day]); // the small calendar: its days side by side
  const shownDays = () => (S.day === 'tour' ? D.days
    : WINDOW ? winDays().map((day) => D.days.find((d) => d.date === day) || { date: day, full: day }) // an item outside the tournament's days
      : D.days.filter((d) => d.date === S.day));
  const Y = (min) => (min - D.from) * PXM;
  const LANE = 112; // the Calendar items lane's width when it is shown
  let LW = 0; // the lane's width in this render: 0 unless an item on the shown days has no column to sit in
  /* ---- the slice (SLICE-7 a): an embed may show only some tables, no Events lane, Hours mode from the start;
     the "Full calendar" toggle (state in localStorage) shows everything and every toolbar ---- */
  const SLICE = {
    toggle: !!root.dataset.sliceToggle,
    tables: root.dataset.sliceTables != null ? root.dataset.sliceTables.split(',').filter(Boolean).map(Number) : null,
    lane: root.dataset.sliceLane !== '0',
    paint: !!root.dataset.slicePaint,
  };
  const sliceKey = 'rcj-calendar-full';
  S.full = false;
  try { S.full = !SLICE.toggle || localStorage.getItem(sliceKey) === '1'; } catch (e) { S.full = !SLICE.toggle; }
  const sliced = () => WINDOW || (SLICE.toggle && !S.full);
  const sliceTables = () => {
    if (WINDOW) return D.tables.filter((t) => WIN.tables.includes(t.id));
    const all = sliced() && SLICE.tables ? D.tables.filter((t) => SLICE.tables.includes(t.id)) : D.tables;
    if (S.newCols) return all.filter((t) => t.group === S.newCols.group).concat(S.newCols.tables);
    const typed = (t) => !S.fieldTypes.size || D.by !== 'location' || S.fieldTypes.has(D.locationTypes[t.id]);
    return (VENUE ? all.filter((t) => (!S.show || SHOW_GROUPS[S.show].includes(t.group)) && showPicked(t)) : all).filter(typed);
  };
  /* The Show pick list: a room or other location by its own entry, a field by a picked league it
     serves (a field listing no league serves every league of its group). */
  const showPicked = (t) => {
    if (!S.picks.size) return true;
    if (t.group === 'room') return S.picks.has('rooms');
    if (t.group === 'other') return S.picks.has('other');
    const ids = [...S.picks].filter((v) => v.startsWith(t.group + ':')).map((v) => +v.split(':')[1]);
    return ids.length > 0 && (!t.leagues.length || t.leagues.some((l) => ids.includes(l)));
  };
  function applySlice() {
    root.classList.toggle('sliced', sliced());
    const b = $('[data-slice-btn]');
    if (b) { b.setAttribute('aria-pressed', S.full ? 'true' : 'false'); b.textContent = S.full ? 'Back to the slice' : 'Full calendar'; }
  }
  /* A calendar item sits in the column of a location it holds, or is a band across the columns
     of its scope; one with neither among the shown columns waits in the Calendar items lane. The
     small calendar's lane holds only the items that hold no location (it has no columns then). */
  function inLane(e, ids) {
    if (WINDOW) return !cardsIn(e).length;
    if (cardsIn(e).some((t) => ids.has(t))) return false;
    return !(hasBand(e) && !e.cancelled && (e.tables || []).some((t) => ids.has(t)));
  }
  const EMPTY_W = 56; // a column with nothing on the shown days: narrow, so the busy ones get the room
  function columns(days, hostW) {
    const hidden = {}, visible = {}, busy = {};
    const dates = new Set(days.map((d) => d.date));
    for (const m of D.matches) {
      if (m.table == null || !dates.has(m.day)) continue;
      const st = matchState(m);
      if (st !== 'hide') busy[m.table] = true;
      if (S.level === 'every') (st === 'hide' ? hidden : visible)[m.table] = true;
    }
    const evs = D.events.filter((e) => e.segments.some((s) => dates.has(s.day)) && eventState(e) !== 'hide');
    for (const e of evs) for (const t of (e.held || [])) busy[t] = true;
    const shown = sliceTables();
    const coll = (t) => !!hidden[t.id] && !visible[t.id];
    const ids = new Set(shown.filter((t) => !coll(t)).map((t) => t.id));
    if (WINDOW) LW = WIN.lane ? (shown.length ? LANE : Math.max(LANE, Math.floor((hostW - 60) / days.length))) : 0;
    else {
      const laneOk = !(sliced() && !SLICE.lane);
      LW = laneOk && (evs.some((e) => inLane(e, ids)) || PROP.items.some((p) => !(p.tables || []).length) || !shown.length) ? LANE : 0;
    }
    // On the Fields & rooms page every column is wide enough for its name: none is "empty".
    const empty = (t) => !VENUE && !busy[t.id] && !S.paint && !PROP.items.some((p) => (p.tables || []).includes(t.id));
    const live = shown.filter((t) => !coll(t)), nEmpty = live.filter(empty).length, nFull = live.length - nEmpty;
    const one = days.length === 1, ew = one ? EMPTY_W : 28;
    const avail = (hostW - 50) / days.length - LW - (shown.length - live.length) * 12 - nEmpty * ew;
    // The small calendar's and Fields & rooms' few columns fill their box (sideways scrolling only below the minimum).
    const cw = nFull ? clamp(Math.floor(avail / nFull), WINDOW ? 60 : one ? 80 : 38, WINDOW || VENUE ? Infinity : one ? 220 : 120) : 0;
    let x = LW, prev = null;
    return shown.map((t) => {
      const col = coll(t), w = col ? 12 : empty(t) ? Math.min(ew, cw || ew) : cw;
      const g = { id: t.id, x, w, col, empty: !col && empty(t), gs: prev !== null && t.group !== prev };
      prev = t.group; x += w; return g;
    });
  }
  function laneLayout(list) {
    const out = new Map(), sorted = [...list].sort((a, b) => a.s - b.s);
    let cluster = [], end = 0;
    const flush = () => {
      const tracks = [];
      cluster.forEach((e) => {
        let i = tracks.findIndex((t) => t <= e.s);
        if (i < 0) { i = tracks.length; tracks.push(0); }
        tracks[i] = e.e; out.set(e.k, { i });
      });
      cluster.forEach((e) => { out.get(e.k).n = tracks.length; });
      cluster = [];
    };
    for (const e of sorted) {
      if (cluster.length && e.s >= end) flush();
      cluster.push(e); end = cluster.length === 1 ? e.e : Math.max(end, e.e);
    }
    if (cluster.length) flush();
    return out;
  }

  /* ---- scope text ---- */
  function scopeText(sc) {
    if (sc.kind === 'competition') return 'Whole tournament';
    const parts = sc.disciplines.map((d) => (D.disciplines.find((x) => x.key === d) || { label: d }).label)
      .concat(sc.leagues.filter((i) => LG[i]).map((i) => LG[i].name))
      .concat(sc.teams.length === 1 ? [(TEAM[sc.teams[0]] || { name: 'a team' }).name] : sc.teams.length ? [sc.teams.length + ' teams'] : []);
    return parts.join(' + ');
  }
  function badge(e, big) {
    const sc = e.scope;
    const parts = sc.disciplines.map((d) => d.toUpperCase()).concat(sc.leagues.filter((i) => LG[i]).map((i) => LG[i].abbrev));
    if (sc.teams.length === 1) parts.push('TEAM'); else if (sc.teams.length) parts.push('GROUP ' + sc.teams.length);
    return h('span', { class: 'cal2-sb k-' + sc.kind + (big ? ' lg' : ''), title: scopeText(sc) }, parts.length ? parts.join('+') : 'ALL');
  }
  const hasLabel = (e, l) => e.scheduling === l;
  const labelClass = (e) => (hasLabel(e, 'avoid') ? ' avoid' : hasLabel(e, 'try') ? ' tta' : '');
  function hexHs(hex) { // "#rrggbb" -> [hue, saturation %] for the --eh / --es variables
    const n = parseInt(hex.slice(1), 16), r = (n >> 16 & 255) / 255, g = (n >> 8 & 255) / 255, b = (n & 255) / 255;
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn, l = (mx + mn) / 2;
    let hue = 0;
    if (d) hue = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
    return [Math.round(((hue * 60) + 360) % 360), Math.round(d ? d / (1 - Math.abs(2 * l - 1)) * 100 : 0)];
  }
  function eventStyle(e) {
    if (e.colour && /^#[0-9a-f]{6}$/i.test(e.colour)) { const [ch, cs] = hexHs(e.colour); return '--eh:' + ch + ';--es:' + cs + '%'; }
    let hh = 260, ss = '25%';
    if (e.kind === 'lunch') { hh = 38; ss = '85%'; }
    else if (e.kind === 'ceremony' || e.kind === 'award') { hh = 330; ss = '45%'; }
    else if (e.kind === 'briefing' || e.kind === 'recap') { hh = 205; ss = '50%'; }
    else if (hasLabel(e, 'avoid')) { hh = 0; ss = '0%'; }
    else if (e.scope.teams.length) { const t = TEAM[e.scope.teams[0]]; hh = t ? LG[t.league].hue : 20; ss = '55%'; }
    else if (e.scope.leagues.length && LG[e.scope.leagues[0]]) { hh = LG[e.scope.leagues[0]].hue; ss = '50%'; }
    return '--eh:' + hh + ';--es:' + ss;
  }
  /* An event is drawn as a band across the tables of the leagues in its scope (P-C4): a team's
     event more lightly, an info-only one not at all, and one that holds a table has its own block. */
  /* A venue-wide item (lunch, blocked, soft, info) stays a band even when it names a location. */
  const cardsIn = (e) => (e.venue ? [] : (e.held || []));
  const hasBand = (e) => !e.info && !cardsIn(e).length && (e.tables || []).length > 0;
  function bandRuns(e, cols) { // runs of neighbouring columns the event covers
    const runs = []; let cur = null;
    for (const c of cols) {
      if ((e.tables || []).includes(c.id)) { if (!cur) { cur = { x: c.x, end: c.x + c.w }; runs.push(cur); } else cur.end = c.x + c.w; }
      else cur = null;
    }
    return runs;
  }
  /* ---- a card: line 1 the time and the code or name, line 2 the teams, line 3 the people
     (a seat nobody fills is an amber '?'). A short card shows the time and the teams, then the
     people; a tiny one only its first line; a narrow one (Whole tournament) starts with the time only. ---- */
  const missingSeats = (it) => (it.people || []).reduce((n, p) => n + p.missing, 0);
  function teamsText(it) {
    if (!it.scope) return it.home + (it.away ? ' - ' + it.away : '');
    const sc = it.scope;
    if (sc.teams.length) return sc.teams.map((t) => (TEAM[t] || { name: 'a team' }).name).join(', ');
    return sc.kind === 'competition' ? '' : scopeText(sc);
  }
  // The "!" next to the name of someone who does not meet what a role asks for (role_mark.js shows
  // why). No button: a card is one already. The empty title keeps the card's own from opening too.
  const roleMark = (text) => text ? h('b', { class: 'role-mark', 'data-role-mark': text, title: '' }, '!') : null;
  function peopleLine(list) {
    const out = [];
    for (const p of list || []) {
      if (!p.names.length && !p.missing) continue;
      if (out.length) out.push(' · ');
      const label = p.label;
      if (label) out.push(label + ': ');
      // The mark before the name: a narrow card cuts off the end of the line.
      p.names.forEach((n, i) => { out.push(i ? ', ' : '', roleMark((p.marks || {})[i]), n); });
      for (let i = 0; i < p.missing; i++) out.push(p.names.length || i ? ', ' : '', h('b', { class: 'cal2-q', title: p.label + ': nobody yet' }, '?'));
    }
    return out.length ? out : null;
  }
  const peopleTitle = (list) => (list || []).filter((p) => p.names.length || p.missing)
    .map((p) => ' · ' + p.label + ': ' + p.names.map((n, i) => (p.marks || {})[i] ? n + ' (! ' + p.marks[i] + ')' : n)
      .concat(Array(p.missing).fill('? (nobody yet)')).join(', ')).join('');
  function cardBody(it, start, title, px, w = 99) {
    // A run reads "Line Followers · #37 · RL#1:05 · R2" on one line: the team first, so a narrow
    // card clips the reference, not the team.
    const run = it.kind === 'run', tm = hhmm(start), teams = run ? teamsText(it) + ' · ' + title : teamsText(it), ppl = peopleLine(it.people);
    if (run) title = '';
    const line = (cls, ...kids) => h('div', { class: cls }, ...kids);
    const first = w < 50 ? [line('c1 solo', h('b', {}, tm))] : null;
    if (px < 17) return first || [line('c1', h('b', {}, tm), ' ', teams || title)];
    if (first) return first.concat(line('c2', teams || title), ppl ? line('c3', ...ppl) : null);
    if (px < 38) return [line('c1', h('b', {}, tm), ' ', teams || title), ppl ? line('c3', ...ppl) : teams && title ? line('c2', title) : null];
    return [line('c1 solo', h('b', {}, tm + ' ' + title)), teams ? line('c2', teams) : null, ppl ? line('c3', ...ppl) : null];
  }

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
      const spots = cs.length ? cs.map((c) => ({ x: c.x + slot(c).i * c.w / slot(c).n, w: c.w / slot(c).n, c })) : [{ x: 2, w: Math.max(LW - 4, 60), c: null }];
      for (const sp of spots) {
        const rs = h('i', { class: 'cal2-prop-rs', title: 'Drag to change the length' });
        const el = h('div', { class: 'cal2-prop ' + (p.level || 'ok'), role: 'group', 'data-prop': p.id, tabindex: '0',
          title: p.name + ' · ' + hhmm(p.start) + '-' + hhmm(p.end) + (p.reasons && p.reasons.length ? ' · ' + p.reasons.join('; ') : ''),
          style: 'left:' + sp.x + 'px;width:' + sp.w + 'px;top:' + Y(p.start) + 'px;height:' + Math.max(8, (p.end - p.start) * PXM - 1) + 'px' },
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
      const dm = Math.round((x.clientY - y0) / PXM / 5) * 5;
      if (Math.abs(x.clientY - y0) > 2 || Math.abs(x.clientX - x0) > 2) moved = true; // down or sideways (another column or day)
      if (mode === 'resize') p.end = Math.max(p.start + 5, Math.min(D.to, e0 + dm));
      else {
        p.start = Math.max(D.from, Math.min(D.to - dur, s0 + dm)); p.end = p.start + dur;
        // Several days side by side: the day under the pointer is the item's day.
        const under = G.days.length > 1 && [...host().querySelectorAll('.cal2-dbody[data-day]')]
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
  let G = null; // geometry of the last render
  let gridW = 0; // the host's width when the last render ended: the resize observer re-renders only for another one
  function renderGrid() {
    const el = host();
    const sl = el.scrollLeft, st = el.scrollTop;
    el.replaceChildren();
    const days = shownDays();
    const cols = columns(days, el.clientWidth || 1000);
    const total = LW + cols.reduce((a, c) => a + c.w, 0);
    const rows = (D.to - D.from), height = rows * PXM;
    const league = selLeague();
    G = { days, cols, league, lw: LW };
    const cal = h('div', { class: 'cal2-cal' });
    const gut = h('div', { class: 'cal2-gut' }, h('div', { class: 'cal2-ghd' }));
    const gb = h('div', { class: 'cal2-gbody', style: 'height:' + height + 'px' });
    for (let m = Math.ceil(D.from / 60) * 60; m <= D.to; m += 60) gb.append(h('div', { class: 'cal2-tick' + (m === D.from ? ' first' : ''), style: 'top:' + Y(m) + 'px' }, hhmm(m)));
    gut.append(gb); cal.append(gut);
    G.gutter = gb; // band labels with no empty column go here
    for (const day of days) cal.append(renderDay(day, cols, total, height, league));
    el.append(cal);
    el.scrollLeft = sl; el.scrollTop = st;
    gridW = el.clientWidth;
    if (SHIFT) drawShiftGhosts();
  }
  /* Runs of neighbouring columns of one group (Soccer fields, Rooms, Referees...): the header above their names. */
  function groupRuns(cols) {
    const runs = [];
    for (const c of cols) {
      const t = TBL[c.id], last = runs[runs.length - 1];
      if (last && last.group === t.group) last.n++; else runs.push({ group: t.group, label: t.groupLabel || '', n: 1 });
    }
    return runs;
  }
  function renderDay(day, cols, total, height, league) {
    const g = h('div', { class: 'cal2-dg', style: 'width:' + total + 'px' });
    const test = (t) => TBL[t.id] && TBL[t.id].test;
    const tpl = (LW ? LW + 'px ' : '') + cols.map((c) => c.w + 'px').join(' ');
    let at = 0;
    g.append(h('div', { class: 'cal2-dhead' },
      // A narrow small-calendar day reads "Sat 10 Apr"; a day outside the tournament dates is marked.
      h('div', { class: 'cal2-dtitle' + (day.outside ? ' outside' : '') }, WINDOW && total < 180 && day.short ? day.short : day.full),
      h('div', { class: 'cal2-grow', style: 'grid-template-columns:' + tpl },
        LW ? h('div', { class: 'cal2-gh' }) : null,
        groupRuns(cols).map((r) => {
          const span = cols.slice(at, at + r.n).reduce((a, c) => a + c.w, 0), first = at === 0;
          at += r.n;
          return h('div', { class: 'cal2-gh' + (first ? '' : ' gs'), style: 'grid-column:span ' + r.n, title: r.label }, span > 50 ? r.label : '');
        })),
      h('div', { class: 'cal2-lhead', style: 'grid-template-columns:' + tpl },
        LW ? h('div', { class: 'cal2-lh lane' }, 'Calendar items') : null,
        cols.map((c) => {
          const t = TBL[c.id], small = VENUE ? [t.typeLine, test(c) ? 'test' : ''].filter(Boolean).join(' · ') : test(c) ? 'test' : t.badge;
          const cls = 'cal2-lh' + (test(c) ? ' test' : '') + (c.col ? ' coll' : '') + (c.gs ? ' gs' : '') + (c.w < 40 ? ' narrow' : '') + (t.proposed ? ' cal2-lhnew' : '');
          if (t.proposed) return h('div', { class: cls, title: t.name + ': added when you save' }, h('span', {}, t.name), h('small', {}, t.typeLine || 'new'));
          if (VENUE && !c.col) { // a button: opens the location's panel
            return h('button', { type: 'button', class: cls + ' cal2-lhbtn' + (S.col === c.id ? ' pick' : ''), 'aria-pressed': S.col === c.id ? 'true' : 'false',
              title: 'Open ' + t.name + ': name, type, leagues, hours', onclick: () => selectColumn(c.id) },
            h('span', { class: 'cal2-lhname' }, h('b', { title: t.name }, t.name), h('i', { class: 'cal2-pen', 'aria-hidden': 'true' }, '✎')), small ? h('small', {}, small) : null);
          }
          return h('div', { class: cls,
            title: c.col ? t.name + ': everything is hidden by the filter' : t.name + (test(c) ? ' (test field)' : '') },
          c.col ? '' : h('span', {}, t.short || t.name, roleMark(t.mark)), c.col || !small ? null : h('small', {}, small));
        }))));
    const body = h('div', { class: 'cal2-dbody', 'data-day': day.date, style: 'height:' + height + 'px' });
    if (LW) body.append(h('div', { class: 'cal2-lanebg', style: 'width:' + LW + 'px' }));
    // grid lines: the selected league's slot length on a day it has a start, else 15 minutes
    const grid = gridFor(league, day.date);
    const first = grid.anchor + Math.ceil((D.from - grid.anchor) / grid.step) * grid.step;
    for (let t = first; t <= D.to; t += grid.step) {
      body.append(h('div', { class: 'cal2-gl' + (t % 60 === 0 ? ' hr' : ''), style: 'top:' + Y(t) + 'px' }));
    }
    for (const c of cols) {
      const t = TBL[c.id];
      body.append(h('div', { class: 'cal2-col' + (test(c) ? ' test' : '') + (c.col ? ' coll' : '') + (c.empty ? ' empty' : '') + (c.gs ? ' gs' : '') + (t.proposed ? ' cal2-colnew' : '') + (VENUE && S.col === c.id ? ' pick' : ''), style: 'left:' + c.x + 'px;width:' + c.w + 'px' }));
      if (c.col) continue;
      const spans = t.windows[day.date];
      if (Object.prototype.hasOwnProperty.call(t.windows, day.date)) { // closed outside the playing times
        const open = (spans || []).slice().sort((a, b) => a[0] - b[0]);
        let from = D.from;
        for (const [a, b] of open) { // the field's available windows get a light green tint
          const lo = Math.max(a, D.from), hi = Math.min(b, D.to);
          if (hi > lo) body.append(h('div', { class: 'cal2-open', style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(lo) + 'px;height:' + (hi - lo) * PXM + 'px' }));
        }
        for (const [a, b] of open.concat([[D.to, D.to]])) {
          if (a > from) body.append(h('div', { class: 'cal2-closed', style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(from) + 'px;height:' + (Math.min(a, D.to) - from) * PXM + 'px' }));
          from = Math.max(from, b);
        }
      }
    }
    const colOf = (id) => cols.find((c) => c.id === id);
    const ids = new Set(cols.filter((c) => !c.col).map((c) => c.id));
    const events = D.events.map((e) => ({ e, seg: e.segments.find((s) => s.day === day.date) }))
      .filter((x) => x.seg && eventState(x.e) !== 'hide');
    const items = D.matches.filter((m) => m.day === day.date && m.table != null && matchState(m) !== 'hide' && colOf(m.table) && !colOf(m.table).col);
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
    const evClass = (e) => labelClass(e) + (eventState(e) === 'grey' ? ' dim' : '') + (e.draft ? ' draft' : '') + (e.cancelled ? ' cancelled' : '') + (e.pub === 'changed' ? ' chg' : '') + (S.sel.has('event:' + e.id) ? ' sel' : '') + (FLASH.has('event:' + e.id) ? ' flash' : '');
    const evTitle = (e, seg) => e.name + ' · ' + scopeText(e.scope) + ' · ' + hhmm(seg.start) + '-' + hhmm(seg.end) + (e.info ? ' · info only' : '') + pubNote(e, ' · ') + peopleTitle(e.people);
    function wireEvent(el, e, seg, from = null) { // select, open; drag to another time, and from a location's column to another location
      const ed = e.edit && e.segments.length === 1 && !WINDOW;
      wireItem(el, 'event:' + e.id, e.url, !!e.url); // Cancelled items open for Reinstate, but never drag.
      if (ed) {
        el.setAttribute('draggable', 'true');
        el.addEventListener('dragstart', (x) => startDrag(x, { kind: 'event', obj: e, from, grab: x.clientY - el.getBoundingClientRect().top, dur: seg.end - seg.start, key: 'event:' + e.id }, el));
        el.addEventListener('dragend', endDrag);
      }
      return el;
    }
    /* The widest run of neighbouring columns among `cs` with no card between s and e (null: none wide enough). */
    function widestFree(cs, date, s, e) {
      const busy = (c) => D.matches.some((m) => m.table === c.id && m.day === date && m.start < e && m.start + m.dur > s && matchState(m) !== 'hide')
        || D.events.some((x) => (x.held || []).includes(c.id) && eventState(x) !== 'hide' && x.segments.some((g) => g.day === date && g.start < e && g.end > s));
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
      const words = [e.name, e.scope.kind === 'competition' ? 'everyone' : scopeText(e.scope)];
      const where = (e.locations || []).map((t) => (TBL[t] || {}).name).filter(Boolean);
      if (where.length) words.push(where.join(', '));
      if (hasLabel(e, 'avoid')) words.push('Avoid'); else if (hasLabel(e, 'try')) words.push('Try to avoid');
      for (const run of bandRuns(e, cols)) {
        body.append(wireEvent(h('div', { class: 'cal2-band ' + (big ? 'big' : 'hatch') + (teamOnly ? ' light' : '') + evClass(e),
          role: 'button', tabindex: '0', 'data-key': 'event:' + e.id, 'aria-label': words.join(', ') + ', ' + hhmm(seg.start) + ' to ' + hhmm(seg.end),
          title: evTitle(e, seg),
          style: eventStyle(e) + ';left:' + run.x + 'px;width:' + (run.end - run.x) + 'px;top:' + Y(seg.start) + 'px;height:' + (seg.end - seg.start) * PXM + 'px' }), e, seg));
        // The words go in the widest stretch of the band's columns with no card then (never over a card), else in the time gutter.
        const free = widestFree(cols.filter((c) => !c.col && c.x >= run.x && c.x + c.w <= run.end), day.date, seg.start, seg.end);
        const lbl = h('div', { class: 'cal2-bandlbl', title: evTitle(e, seg), style: eventStyle(e) + ';left:' + (free ? free.x : 0) + 'px;width:' + (free ? free.w : 44) + 'px;top:' + Y(seg.start) + 'px;height:' + (seg.end - seg.start) * PXM + 'px' },
          h('span', {}, words.join(' · ')));
        wireItem(lbl, 'event:' + e.id, e.url, !!e.url); // a click on the words selects the band
        (free ? body : G.gutter).append(lbl);
      }
    }
    for (const { e, seg } of events) { // an item holding locations: a card in each of their columns
      for (const t of cardsIn(e)) {
        const c = colOf(t);
        if (!c || c.col) continue;
        const L = side.get('event:' + e.id + ':' + c.id) || { i: 0, n: 1 }, ew = (c.w - 2) / L.n;
        const box = 'left:' + (c.x + 1 + L.i * ew) + 'px;width:' + ew + 'px;top:' + Y(seg.start) + 'px;height:' + ((seg.end - seg.start) * PXM - 1) + 'px';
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
        const px = (seg.end - seg.start) * PXM - 1;
        body.append(wireEvent(h('div', { class: 'cal2-ev cal2-card' + (px < 30 ? ' tight' : '') + (missingSeats(e) ? ' short' : '') + (e.edit && e.segments.length === 1 ? '' : ' fixed') + evClass(e),
          role: 'button', tabindex: '0', 'data-key': 'event:' + e.id,
          'aria-label': e.name + (e.cancelled ? ' (cancelled)' : '') + ', ' + scopeText(e.scope) + ', ' + TBL[c.id].name + ', ' + hhmm(seg.start) + ' to ' + hhmm(seg.end) + pubNote(e, ', ') + peopleTitle(e.people),
          title: evTitle(e, seg), style: eventStyle(e) + ';' + box },
        e.cancelled ? h('span', { class: 'pill danger' }, 'Cancelled') : null, ...cardBody(e, seg.start, e.name, px, c.w)), e, seg, D.by === 'location' ? t : null));
      }
    }
    const lane = events.filter(({ e }) => inLane(e, ids));
    const lay = laneLayout(lane.map(({ e, seg }) => ({ k: e.id, s: seg.start, e: seg.end })));
    for (const { e, seg } of (LW ? lane : [])) {
      const L = lay.get(e.id), w = (LW - 4) / L.n, ed = e.edit && e.segments.length === 1;
      const el = h('div', { class: 'cal2-ev' + (ed ? '' : ' fixed') + evClass(e),
        role: 'button', tabindex: '0', 'data-key': 'event:' + e.id,
        'aria-label': e.name + (e.cancelled ? ' (cancelled)' : '') + ', ' + scopeText(e.scope) + ', ' + hhmm(seg.start) + ' to ' + hhmm(seg.end) + pubNote(e, ', '),
        title: e.kind === 'count' ? e.kindLabel : evTitle(e, seg),
        style: eventStyle(e) + ';left:' + (2 + L.i * w) + 'px;width:' + (w - 2) + 'px;top:' + Y(seg.start) + 'px;height:' + ((seg.end - seg.start) * PXM - 1) + 'px' },
      badge(e), h('b', {}, e.name), e.cancelled ? h('span', { class: 'pill danger' }, 'Cancelled') : '', h('span', { class: 'tm' }, hhmm(seg.start) + '-' + hhmm(seg.end)));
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
      const c = colOf(m.table), st = matchState(m), px = m.dur * PXM - 1, L = side.get(m);
      const where = TBL[m.table].name, teams = teamsText(m);
      const inner = c.w - (D.by === 'people' ? 10 : 1), w = inner / L.n;
      const el = h('div', { 'data-pub': m.pub || null, class: 'cal2-m cal2-card k-' + m.kind + (px < 30 || w < 50 ? ' tight' : '') + (missingSeats(m) ? ' short' : '') + (m.problem ? ' problem' : '') + (m.done ? ' done' : '') + (m.pending ? ' pend' : '') + (m.cancelled ? ' cancelled' : '') + (m.outside ? ' outside' : '') + (S.sel.has(key) ? ' sel' : '') + (FLASH.has(key) ? ' flash' : '') + (st === 'grey' ? ' dim' : ''),
        role: 'button', tabindex: '0', 'data-key': key, draggable: m.edit && !WINDOW ? 'true' : null,
        'aria-label': m.code + (m.cancelled ? ' (cancelled)' : '') + (teams ? ', ' + teams : '') + ', ' + where + ' ' + hhmm(m.start) + pubNote(m, ', ') + peopleTitle(m.people),
        title: m.code + (teams ? ' · ' + teams : '') + ' · ' + where + ' ' + hhmm(m.start) + pubNote(m, ' · ') + (m.problem ? ' · ' + m.problem : '') + (m.outside ? ' · outside the tournament dates: move it into the tournament' : '') + peopleTitle(m.people),
        style: (m.scope ? eventStyle(m) + ';' : '') + '--lh:' + hue(m) + ';left:' + (c.x + 1 + L.i * w) + 'px;width:' + (w - 1) + 'px;top:' + Y(m.start) + 'px;height:' + px + 'px' },
      m.cancelled ? h('span', { class: 'pill danger' }, 'Cancelled') : null, ...cardBody(m, m.start, m.code, px, w));
      wireItem(el, key, m.url, !!m.url);
      if (m.edit && !WINDOW) {
        el.addEventListener('dragstart', (x) => startDrag(x, { kind: 'match', obj: m, grab: x.offsetY, dur: m.dur, key }, el));
        el.addEventListener('dragend', endDrag);
      }
      body.append(el);
    }
    if (!WINDOW && !RO) { // the small calendar's only drag is the page's own item (startPropDrag)
      body.addEventListener('dragover', (x) => onOver(x, body));
      body.addEventListener('dragleave', (x) => { if (!body.contains(x.relatedTarget)) clearGhost(); });
      body.addEventListener('drop', (x) => onDrop(x, body));
      body.addEventListener('mousedown', (x) => (VENUE ? venueDown(x, body, day, cols) : S.paint ? startPaint(x, body, day, cols) : S.area ? startArea(x, body) : startDraw(x, body, day)));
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
      const runs = g.ms.some((m) => m.kind === 'run'), word = runs ? ' runs' : ' matches';
      const editable = !runs && g.ms.every((m) => m.edit);
      const grey = g.ms.every((m) => matchState(m) === 'grey');
      const el = h('div', { class: 'cal2-gb' + (grey ? ' dim' : '') + (g.ms.every((m) => S.sel.has(realKey(m))) ? ' sel' : ''), role: 'button', tabindex: '0',
        draggable: editable ? 'true' : null, 'data-block': gk, 'data-key': 'block:' + gk,
        'aria-label': g.name + ': ' + g.ms.length + word + ', ' + hhmm(s) + ' to ' + hhmm(e) + '. Enter zooms in.',
        title: g.name + ': ' + g.ms.length + word + ', ' + hhmm(s) + '-' + hhmm(e) + (runs ? '. Click to zoom in. A round of runs does not move as a block: drag the runs themselves.' : '. Click to zoom in; drag to move the whole round (you see a preview first).'),
        style: '--lh:' + (LG[g.league] ? LG[g.league].hue : 0) + ';left:' + (a.x + 1) + 'px;width:' + (z.x + z.w - a.x - 2) + 'px;top:' + Y(s) + 'px;height:' + ((e - s) * PXM - 1) + 'px' },
      h('b', {}, g.name), h('div', {}, g.ms.length + word + ' · ' + hhmm(s) + '-' + hhmm(e)),
      h('div', {}, TBL[a.id].name + (a === z ? '' : ' - ' + TBL[z.id].name)));
      const zoom = () => { S.sel.clear(); g.ms.forEach((m) => S.sel.add(realKey(m))); setLevel('every'); toast('Zoomed in: ' + g.ms.length + word + ' of ' + g.name + ' selected', 'ok'); };
      el.addEventListener('click', zoom);
      el.addEventListener('keydown', (x) => { if (x.key === 'Enter') { x.preventDefault(); zoom(); } });
      if (editable) {
        el.addEventListener('dragstart', (x) => startDrag(x, { kind: 'block', obj: Object.assign({ key: gk }, g), grab: 0, startY: x.clientY, top: s, dur: e - s, key: 'block:' + gk }, el));
        el.addEventListener('dragend', endDrag);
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
    const it = key.startsWith('event:') ? EVENT[key.slice(6)] : MATCH[key];
    if (!it || !window.rcj) return;
    const dayName = (d) => (D.days.find((x) => x.date === d) || { full: d }).full;
    const place = (ids) => ids.map((t) => (TBL[t] || {}).name).filter(Boolean).join(', ');
    const lines = it.cancelled ? ['Cancelled'] : [];
    if (it.scope) {
      it.segments.forEach((s) => lines.push(dayName(s.day) + ', ' + hhmm(s.start) + '–' + hhmm(s.end)));
      lines.push(place(it.locations || []) || 'Location to be confirmed');
      lines.push(it.scope.kind === 'competition' ? 'For everyone' : 'For ' + scopeText(it.scope));
      lines.push(it.kindLabel);
    } else {
      lines.push(dayName(it.day) + ', ' + hhmm(it.start) + '–' + hhmm(it.start + it.dur));
      lines.push(place([it.table]));
      lines.push(it.group + ' · ' + it.code);
      if (it.result) lines.push('Result: ' + it.result);
    }
    window.rcj.dialog.info({ title: it.scope ? it.name : teamsText(it), lines, anchor, action: 'Close' });
  }

  function pubNote(m, sep) { return PUB_WORDS[m.pub] ? sep + PUB_WORDS[m.pub] : ''; }

  /* ---- selection ---- */
  function selection() {
    return [...S.sel].map((k) => { const [kind, id] = k.split(':'); return { key: k, kind, id: +id, item: kind === 'event' ? EVENT[id] : MATCH[k] }; }).filter((s) => s.item);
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
      li.append(input, ' ', h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary', 'data-once-remove': '' }, 'Remove'));
      atList.append(li);
    }
  }
  async function remLoad() {
    const seq = ++REM.seq, keys = remKeys();
    if (!keys.length) { REM.data = null; remRender(); return; }
    const r = await fetch(D.urls.reminders + '?items=' + encodeURIComponent(keys.join(',')), { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (seq !== REM.seq) return;
    REM.data = await r.json();
    if (!REM.data.levels.some((l) => l.id === REM.level)) REM.level = 'items';
    { const l = REM.data.levels.find((x) => x.id === REM.level) || { rows: [], at: [] }; remSetRows(l.rows, l.at); }
    remRender();
  }
  function remRender() {
    const box = $('[data-rem]'), d = REM.data;
    $('[data-rem-count]').textContent = d ? 'Selected (' + d.selected + ')' : 'Nothing selected';
    const ul = $('[data-rem-selected]'); ul.replaceChildren();
    if (d) for (const c of d.categories) ul.append(h('li', {}, c.label + ' (' + c.count + '): ' + c.items.map((i) => i.name).join(', ') + (c.count > c.items.length ? ' …' : '')));
    const lv = $('[data-rem-levels]'); lv.replaceChildren();
    if (d) for (const l of d.levels) {
      const radio = h('input', { type: 'radio', name: 'rem-level', value: l.id }); radio.checked = l.id === REM.level;
      radio.addEventListener('change', () => { REM.level = l.id; remSetRows(l.rows || [], l.at || []); remRender(); });
      lv.append(h('label', { class: 'cal2-rem-level' }, radio, ' ', h('b', {}, l.label), h('small', { class: 'cal2-muted' }, ' now: ' + (l.now || 'none'))));
    }
    const cur = d && d.levels.find((l) => l.id === REM.level);
    $('[data-rem-now]').textContent = cur ? 'Now in effect: ' + (cur.now || 'none') : '';
    for (const b of $$('[data-rem-do]')) b.disabled = !d;
    const n = d ? d.selected : 0, lvl = cur ? cur.label.split(':')[0] : '';
    $('[data-rem-do="replace"]').title = cur ? 'Replaces the reminders of ' + (REM.level === 'items' ? n + ' selected items' : lvl.toLowerCase()) : '';
    remPreview();
  }
  function remPreview() {
    clearTimeout(REM.timer);
    REM.timer = setTimeout(async () => {
      const banner = $('[data-rem-summary]'), ul = $('ul', banner); ul.replaceChildren(); banner.hidden = true;
      if (!REM.data) return;
      const rows = remRows(), verb = 'replace';
      const r = await post(D.urls.reminders, { items: remKeys(), level: remLevel(), verb: rows.length ? verb : 'remove', rows, preview: true });
      if (r.json.bullets && r.json.bullets.length) { for (const b of r.json.bullets) ul.append(h('li', {}, b)); banner.hidden = false; }
    }, 150);
  }
  async function remDo(verb) {
    const err = $('[data-rem-error]'); err.hidden = true;
    const rows = remRows();
    if (verb === 'remove') {
      const a = await ask(['Removes every reminder of ' + REM.data.selected + ' selected items (or of the chosen level); they fall back to nothing, not to the default.'], { title: 'Remove all reminders?', strong: true, button: 'Remove all reminders' });
      if (!a.ok) return;
    }
    const r = await post(D.urls.reminders, { items: remKeys(), level: remLevel(), verb, rows, reminder_token: REM.data.reminder_token });
    if (r.status === 200 && r.json.ok) { toast('Saved the reminders', 'ok'); await remLoad(); return; }
    err.textContent = r.json.error || 'Could not save.'; err.hidden = false;
    if (r.json.stale) err.append(' ', h('a', { href: location.href, target: '_blank', rel: 'noopener' }, 'Open latest version in a new tab'));
  }
  function remToggle(open) {
    REM.open = open;
    const dlg = $('[data-rem]');
    if (open && !dlg.open) dlg.showModal(); else if (!open && dlg.open) dlg.close();
    if (open) { REM.level = 'items'; remLoad(); }
  }

  /* ---- shift-click range (P-C21): see calendar_range.js ---- */
  function layoutOf(key) {
    const R = window.CalendarRange, tabs = sliceTables(), days = shownDays();
    const dayIx = (d) => days.findIndex((x) => x.date === d);
    const colIx = (t) => tabs.findIndex((x) => x.id === t);
    if (key.startsWith('event:')) {
      const e = EVENT[+key.split(':')[1]], seg = e && e.segments[0];
      if (!seg || dayIx(seg.day) < 0) return null;
      const held = (e.held || []).map(colIx).filter((i) => i >= 0);
      return { key, pos: R.position(dayIx(seg.day), held.length ? Math.min(...held) : -1, tabs.length), start: seg.start, end: seg.end };
    }
    const m = MATCH[key];
    if (!m || m.day == null || dayIx(m.day) < 0 || colIx(m.table) < 0) return null;
    return { key, pos: R.position(dayIx(m.day), colIx(m.table), tabs.length), start: m.start, end: m.start + m.dur };
  }
  function selectRange(fromKey, toKey) {
    const a = layoutOf(fromKey), b = layoutOf(toKey);
    if (!a || !b) { S.sel.add(toKey); return; }
    const items = selectable().map(layoutOf).filter(Boolean);
    for (const k of window.CalendarRange.rangeBetween(a, b, items)) S.sel.add(k);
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
      const g = D.matches.filter((m) => m.groupKey === el.dataset.block && m.day && matchState(m) === 'show');
      el.classList.toggle('sel', g.length > 0 && g.every((m) => S.sel.has(realKey(m))));
    }
    for (const li of $$('[data-item]')) {
      const box = $('[data-row-select]', li);
      if (box) box.checked = S.sel.has(li.dataset.item);
      li.classList.toggle('sel', S.sel.has(li.dataset.item));
    }
    const n = S.sel.size;
    // One badge style for every count in the bar: "[57] selected", "Publish [49]".
    $('[data-sel-count]').replaceChildren(...(n ? [h('span', { class: 'cal2-badge' }, String(n)), ' selected'] : ['Nothing selected']));
    // One button for both: Unselect all once everything that can be selected is.
    $('[data-select-all]').textContent = allSelected() ? 'Unselect all' : 'Select all';
    // The selection's actions show only with a selection; without one the bar takes no room.
    $('[data-selbar]').classList.toggle('cal2-idle', n === 0);
    $('[data-unplace-btn]').disabled = !unplaceable().length;
    const ms = selection().filter((s) => s.kind === 'match' || s.kind === 'run');
    const stages = new Set(ms.map((s) => s.item.stage));
    // Shift: matches of one stage (they shift together, with the preview on the grid), or runs (each on its own field); never both.
    const okShift = ms.length > 0 && ms.every((s) => s.item.edit && s.item.day) && (
      ms.every((s) => s.kind === 'run') ||
      (ms.every((s) => s.kind === 'match') && stages.size === 1 && D.stages.some((x) => x.id === [...stages][0])));
    const sb = $('[data-shift-btn]');
    sb.disabled = !okShift;
    sb.title = okShift ? 'Move the selected matches or runs earlier or later; the preview draws them on the calendar first (calendar items in the selection stay where they are)'
      : 'Select matches of one stage, or runs, that you may move to shift them';
    for (const b of bulk) {
      const btn = $('[data-bulk="' + b.id + '"]');
      if (btn) btn.disabled = b.enabled ? !b.enabled(selection()) : n === 0;
    }
    if (REM.open) remLoad();
    root.dispatchEvent(new CustomEvent('rcj-calendar-selection', { detail: { selection: selection() } }));
  }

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
      const r = await post(D.urls.shift, Object.assign(d.obj.kind === 'run' ? { kind: 'run', runs: rows } : { matches: rows }, { minutes: delta, preview: true }));
      if (S.drag === d && r.status === 200 && r.json.levels) { d.levels = r.json.levels; d.levelsFor = delta; if (d.last) showGhost(target(d.last.e, d.last.body), d.last.body); }
    }, 120);
  }
  function endDrag() { S.drag = null; renderTray(); clearGhost(); $$('.cal2-mark').forEach((x) => x.remove()); $$('.src').forEach((x) => x.classList.remove('src')); }
  let ghost = null;
  const clearGhost = () => { if (ghost) { ghost.remove(); ghost = null; } };
  async function loadMarks(d) {
    const p = new URLSearchParams({ kind: d.kind === 'event' ? 'event' : 'match', id: d.obj.id, days: shownDays().map((x) => x.date).join(','), from: D.from, to: D.to });
    try {
      const r = await fetch(D.urls.marks + '?' + p, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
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
        const flush = () => { if (run) { body.append(h('div', { class: 'cal2-mark amber', style: 'left:' + d.el.offsetLeft + 'px;width:' + d.el.offsetWidth + 'px;top:' + Y(run.s) + 'px;height:' + (run.e - run.s) * PXM + 'px' })); run = null; } };
        for (const m of ms) {
          const end = m.start + (d.dur || 5);
          if (run && m.start <= run.e) run.e = Math.max(run.e, end); else { flush(); run = { s: m.start, e: end }; }
        }
        flush();
        continue;
      }
      const step = d.marks.step;
      for (const c of G.cols) {
        if (c.col) continue;
        const ms = d.marks.marks.filter((m) => String(m.table) === String(c.id) && m.day === day).sort((a, b) => a.start - b.start);
        let run = null;
        const flush = () => { if (run) { body.append(h('div', { class: 'cal2-mark ' + run.l, style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(run.s) + 'px;height:' + (run.e - run.s) * PXM + 'px' })); run = null; } };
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
      const league = LG[d.obj.league];
      const step = Math.max(5, league ? league.slot : 15);
      const delta = Math.round((e.clientY - d.startY) / PXM / step) * step;
      return { day, delta, start: d.top + delta, end: d.top + delta + d.dur };
    }
    if (d.kind === 'event') {
      const g = gridFor(selLeague(), day);
      const start = clamp(snap(D.from + (y - d.grab) / PXM, g), D.from, D.to - d.dur);
      // From a location's column, the column under the pointer is where it goes (any location).
      const col = d.from != null ? G.cols.find((c) => !c.col && x >= c.x && x < c.x + c.w) : null;
      return { day, start, end: start + d.dur, col };
    }
    if (d.multi) { // time only: the whole selection keeps its tables
      const m = d.obj, g = moveGrid(m, day);
      const start = clamp(snap(D.from + (y - (d.grab || 0)) / PXM, g), D.from, D.to - m.dur);
      // Days apart by the calendar, not by position: a day outside the tournament dates may sit between.
      const delta = Math.round((Date.parse(day) - Date.parse(m.day)) / 86400000) * 1440 + start - m.start;
      const col = G.cols.find((c) => x >= c.x && x < c.x + c.w);
      return { day, start, end: start + m.dur, multi: true, delta, col: col && !col.col ? col : null };
    }
    const col = G.cols.find((c) => x >= c.x && x < c.x + c.w);
    if (!col || col.col) return null;
    const m = d.obj, g = moveGrid(m, day);
    const raw = D.from + (y - (d.grab || 0)) / PXM;
    const start = clamp(snap(raw, g), D.from, D.to - m.dur);
    // A match goes on a soccer field, a run on a rescue field: any other column refuses.
    const table = TBL[col.id], own = table.group === (m.kind === 'run' ? 'rescue' : 'soccer');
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
    const other = hit && MATCH[hit.dataset.key];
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
        const c = G.cols.find((x) => x.id === m.table);
        if (!c || c.col) return null;
        const lv = (d.levels || {})[m.id] || 'ok', s = m.start + t.delta;
        return h('div', { class: 'cal2-ghost ' + (lv === 'red' ? 'bad' : lv === 'amber' ? 'warn' : 'ok') + ' cal2-ghost-one',
          style: 'left:' + c.x + 'px;width:' + c.w + 'px;top:' + Y(s) + 'px;height:' + m.dur * PXM + 'px' }, hhmm(s));
      }).filter(Boolean));
      return;
    }
    if (d.kind === 'block') {
      ghost.className = 'cal2-ghost ok';
      ghost.style.cssText = 'left:' + (d.el.offsetLeft) + 'px;width:' + d.el.offsetWidth + 'px;top:' + Y(t.start) + 'px;height:' + d.dur * PXM + 'px';
      ghost.textContent = (t.delta >= 0 ? '+' : '') + t.delta + ' min: ' + hhmm(t.start);
      return;
    }
    if (d.kind === 'event') {
      const hit = d.idx && d.idx.get(t.day + '|' + t.start);
      if (hit) { cls = 'warn'; text += ' ' + hit.reasons[0]; }
      const gx = t.col ? t.col.x + 1 : d.el.offsetLeft, gw = t.col ? t.col.w - 2 : d.el.offsetWidth;
      if (t.col && t.col.id !== d.from) text += ' ' + TBL[t.col.id].name;
      ghost.style.cssText = 'left:' + gx + 'px;width:' + gw + 'px;top:' + Y(t.start) + 'px;height:' + d.dur * PXM + 'px';
    } else if (t.over) {
      const o = t.over, oc = G.cols.find((c) => c.id === o.table);
      cls = 'swap'; text = 'Swap with ' + o.code + ' (' + hhmm(o.start) + ' ' + TBL[o.table].name + ')';
      ghost.style.cssText = 'left:' + oc.x + 'px;width:' + oc.w + 'px;top:' + Y(o.start) + 'px;height:' + o.dur * PXM + 'px;pointer-events:none';
    } else {
      const mk = t.mark;
      if (mk && t.own) {
        cls = mk.level === 'red' ? 'bad' : mk.level === 'swap' ? 'swap' : 'warn';
        text += ' ' + TBL[t.col.id].name + ' ' + (mk.level === 'red' ? 'NEEDS CONFIRMATION: ' : mk.level === 'swap' ? '' : 'WARN: ') + mk.reasons[0] + (mk.reasons.length > 1 ? ' (+' + (mk.reasons.length - 1) + ')' : '');
      } else if (t.takes === false) { cls = 'bad'; text += ' ' + TBL[t.col.id].name + (d.obj.kind === 'run' || !t.own ? ' REFUSED: not a field of this league' : ' NEEDS CONFIRMATION: does not serve this league'); }
      else text += ' ' + TBL[t.col.id].name + (d.marks ? ' OK' : d.obj.kind === 'run' ? '' : ' (checking...)');
      ghost.style.cssText = 'left:' + t.col.x + 'px;width:' + t.col.w + 'px;top:' + Y(t.start) + 'px;height:' + d.obj.dur * PXM + 'px';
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
      await write(D.urls.eventMove, Object.assign({ event: d.obj.id, token: d.obj.token, start: when }, moved ? { from: d.from, table: t.col.id } : {}));
    } else if (d.kind === 'block') {
      if (!t.delta) return;
      await moveRound(d.obj, t.delta);
    } else {
      const m = d.obj;
      if (m.day === t.day && m.start === t.start && m.table === t.col.id) return;
      if (m.kind === 'run') { await write(D.urls.move, { kind: 'run', id: m.id, version: m.version, start: when, table: t.col.id }); return; }
      const faded = matchState(m) === 'grey';
      const covered = matchUnder(e, d);
      const swapId = covered ? covered.id : t.mark && t.mark.level === 'swap' && t.mark.swap;
      if (swapId) {
        const other = MATCH['match:' + swapId];
        if (!other) { toast('The match in that slot is gone. The calendar was reloaded.', 'bad'); await reload(); return; }
        if (!other.edit) { toast('You may not move ' + other.code + ', so you cannot swap with it. Nothing was changed.', 'bad'); return; }
        await write(D.urls.swap, { a: m.id, b: other.id, versions: { a: m.version, b: other.version }, faded: faded || matchState(other) === 'grey' });
      } else {
        await write(D.urls.move, { match: m.id, version: m.version, start: when, table: t.col.id, faded, stage: STAGE });
      }
    }
  }

  /* ---- drawing a new event in the Events lane; selecting an area ---- */
  function startDraw(e, body, day) {
    if (e.button !== 0 || !D.canAdd || D.archived || S.view !== 'calendar') return;
    const r = body.getBoundingClientRect();
    if (e.target.closest('.cal2-ev, .cal2-m, .cal2-gb, .cal2-prop, .cal2-band, .cal2-bandlbl, .cal2-blk')) return;
    const px = e.clientX - r.left;
    // CAL-A b: a drag on a location's column draws an item held there (people and teams are no locations)
    const col = px >= LW && G && D.by === 'location' ? G.cols.find((c) => !c.col && px >= c.x && px < c.x + c.w) : null;
    if (px >= LW && !col) return;
    e.preventDefault();
    const rowAt = (cy) => D.from + Math.round((cy - r.top) / PXM);
    const a0 = rowAt(e.clientY); let a1 = a0;
    const band = h('div', { class: 'cal2-drawsel', style: col ? 'left:' + col.x + 'px;width:' + col.w + 'px' : 'width:' + (LW - 4) + 'px' }); body.append(band);
    const upd = () => { const s = Math.min(a0, a1), z = Math.max(a0, a1); band.style.top = Y(s) + 'px'; band.style.height = Math.max(6, (z - s) * PXM) + 'px'; };
    upd();
    const mm = (x) => { a1 = clamp(rowAt(x.clientY), D.from, D.to); upd(); };
    const mu = () => {
      removeEventListener('mousemove', mm); removeEventListener('mouseup', mu); band.remove();
      let s = clamp(Math.min(a0, a1), D.from, D.to - 5), z = Math.max(a0, a1);
      if (z - s < 5) z = s + 60;
      const league = selLeague();
      if (league) { // snap to the selected league's slot grid; the form still takes any time
        const g = gridFor(league, day.date);
        s = Math.max(D.from, Math.floor((s - g.anchor) / g.step) * g.step + g.anchor);
        z = Math.max(s + g.step, Math.ceil((z - g.anchor) / g.step) * g.step + g.anchor);
      }
      const p = new URLSearchParams({ date: day.date, start: hhmm(s), end: hhmm(Math.min(z, 1439)), next: location.pathname + location.search });
      if (league) p.append('leagues', league.id);
      if (col) p.append('tables', col.id); // exactly that table, nothing spans several
      location.href = D.urls.eventNew + '?' + p;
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
    const rowAt = (cy) => Math.round((D.from + (cy - r.top) / PXM) / step) * step;
    const a0 = clamp(rowAt(e.clientY), D.from, D.to); let a1 = a0, last = first;
    const band = h('div', { class: 'cal2-drawsel' }); body.append(band);
    const span = () => { const i = live.indexOf(first), j = live.indexOf(last); return live.slice(Math.min(i, j), Math.max(i, j) + 1); };
    const upd = () => {
      const s = Math.min(a0, a1), z = Math.max(a0, a1), cs = span();
      band.style.left = cs[0].x + 'px'; band.style.width = (cs[cs.length - 1].x + cs[cs.length - 1].w - cs[0].x - 2) + 'px';
      band.style.top = Y(s) + 'px'; band.style.height = Math.max(4, (z - s) * PXM) + 'px';
    };
    upd();
    const mm = (m) => { a1 = clamp(rowAt(m.clientY), D.from, D.to); last = colAt(m.clientX - r.left) || last; upd(); };
    const mu = () => {
      removeEventListener('mousemove', mm); removeEventListener('mouseup', mu); band.remove();
      const s = Math.min(a0, a1), z = Math.min(Math.max(a0, a1), 1435), cs = span();
      if (z - s < step) { toast('Drag over the hours you want to change.', 'bad'); return; }
      const tables = cs.map((c) => TBL[c.id]), mine = tables.filter((t) => t.paintable);
      if (!mine.length) { toast('You may not change the open and closed times of ' + (tables.length > 1 ? 'these fields.' : tables[0].name + '.'), 'bad'); return; }
      paintHours(mine, day.date, s, z, tables.filter((t) => !t.paintable));
    };
    addEventListener('mousemove', mm); addEventListener('mouseup', mu);
  }
  async function sendHours(fd) {
    let r, j = {};
    try {
      r = await fetch(D.urls.paint, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': CSRF, Accept: 'application/json' }, body: fd });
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
    const pre = await post(D.urls.moveColumn, Object.assign({}, base, { preview: true }));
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
    const opts = { title: 'Move to ' + j.target + '?', button: j.confirm.length ? 'Move them anyway' : 'Move them', strong: false };
    if (hours) {
      const src = TBL[hours.source], at = hours.since.slice(11);
      opts.tick = { label: 'Also move ' + src.name + "'s hours from " + at + ' on to ' + j.target + ': ' + j.target + ' gets them from then on and ' + src.name + ' has none from then on.' };
    }
    const a = await ask(lines, opts);
    if (!a.ok) return;
    const moveHours = !!(hours && a.tick);
    const r = await post(D.urls.moveColumn, Object.assign({}, base, { move_hours: moveHours ? 1 : 0, confirm: j.confirm.map((x) => x.id) }));
    if (r.status === 200 && r.json.ok && r.json.applied) { toast('Moved ' + r.json.moved.length + ' match' + (r.json.moved.length === 1 ? '' : 'es') + ' to ' + r.json.target + (r.json.refused.length ? ' · ' + r.json.refused.length + ' stayed' : ''), 'ok'); }
    else if (r.status === 200 && r.json.ok) toast('Nothing moved: ' + r.json.refused.concat(r.json.confirm).map((x) => x.code + ': ' + x.messages.join('; ')).join(' · '), 'bad');
    else toast((r.json.errors && r.json.errors.join(' ')) || 'That did not work.', 'bad');
    await reload();
  }
  async function offerMove(from) { // after closing hours: "Move the 6 matches from 14:00 on -> pick a table" or leave them (they show a warning)
    for (const [id, info] of Object.entries(from || {})) {
      const src = TBL[+id]; if (!src) continue;
      const others = D.tables.filter((t) => t.id !== +id && t.group === src.group).map((t) => [t.id, t.name]);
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
    (S.everyDay ? D.days.map((d) => d.date) : [date]).forEach((d) => fd.append('dates', d));
    fd.set('mode', S.hoursMode); fd.set('start', hhmm(s)); fd.set('end', hhmm(z));
    fd.set('digests', JSON.stringify(Object.fromEntries(tables.map((t) => [t.paintId != null ? t.paintId : t.id, t.digest]))));
    const j = await sendHours(fd);
    if (!j) return;
    let msg = 'Saved · ' + j.message;
    if (j.stranded) msg += ' · ' + j.stranded + (j.stranded === 1 ? ' match or run' : ' matches or runs') + ' now sit outside the open times of their field; they stay where they are';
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
    S.zoom = on; PXM = PXM_BASE * (on ? 3 : 1);
    if (S.view === 'calendar') renderGrid();
  }
  /* ---- the Fields & rooms page (VENUE): open a column, paint its hours, filter the groups ---- */
  function selectColumn(id, quiet) {
    S.col = id != null && TBL[id] ? id : null;
    const paintable = S.col != null && !!TBL[S.col].paintable && !D.archived;
    $('[data-hours-bar]').hidden = !paintable;
    host().classList.toggle('paintmode', paintable);
    if (!quiet) root.dispatchEvent(new CustomEvent('rcj-calendar-column', { detail: { id: S.col } }));
    renderAll();
  }
  /* A press on a column: another column opens it; the open one paints its hours (Open / Closed as set in the Hours bar). */
  function venueDown(e, body, day, cols) {
    if (e.button !== 0 || S.view !== 'calendar' || e.target.closest('.cal2-ev, .cal2-band, .cal2-bandlbl, .cal2-blk')) return;
    const x = e.clientX - body.getBoundingClientRect().left;
    const c = cols.find((k) => !k.col && x >= k.x && x < k.x + k.w);
    if (!c || S.newCols) return;
    if (c.id !== S.col) { selectColumn(c.id); return; }
    if (TBL[c.id].paintable && !D.archived) startPaint(e, body, day, [c]);
    else toast('You may not change the open and closed times of ' + TBL[c.id].name + '.', 'bad');
  }
  function showFromList(e) {
    S.picks = new Set(e.detail.values);
    showSummary();
    if (S.col != null && !sliceTables().some((t) => t.id === S.col)) selectColumn(null);
    else renderAll();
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
        const item = k.startsWith('event:') ? EVENT[k.slice(6)] : MATCH[k];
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
    const all = D.matches.filter((m) => m.kind === 'match' && m.groupKey === g.key && m.edit);
    const shown = new Set(g.ms.map((m) => m.id));
    const hidden = all.filter((m) => !shown.has(m.id));
    if (hidden.length) {
      // D-V3-7: never move what the user cannot see. Show everything first, then ask.
      clearFilters(true);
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
      const r = await post(D.urls.shift, Object.assign({}, what, { minutes, confirm }));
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
  let SHIFT = null; // the preview on the grid: {ms, base, minutes, levels, pullable, warnings, collisions}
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
    const r = await post(D.urls.shift, Object.assign(runs ? { kind: 'run', runs: rows } : { matches: rows }, { minutes, preview: true, expand }));
    const j = r.json;
    if (r.status !== 200) {
      toast(j.message || (j.errors && j.errors.join(' ')) || j.error || 'That did not work.', 'bad');
      if (j.stale) { showLatest(); await reload(); }
      return;
    }
    // The shift as the server previewed it: "expand" adds the pulled matches.
    const shifted = runs || !j.matches ? ms : j.matches.map((x) => MATCH['match:' + x.id] || { id: x.id, version: x.version, code: x.code, kind: 'match' });
    SHIFT = {
      ms: shifted, base: base || new Set(ms.map((m) => m.id)), minutes, levels: j.levels || {},
      pullable: j.pullable || [], warnings: j.warnings || [], collisions: j.collisions || null,
    };
    renderShiftBar();
    if (S.view !== 'calendar') { S.view = 'calendar'; renderAll(); } else drawShiftGhosts();
    const first = $('.cal2-shiftghost');
    if (first) first.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  function renderShiftBar() {
    const { ms, minutes, levels, pullable, warnings, collisions } = SHIFT, runs = ms[0].kind === 'run';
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
    const { ms, base, collisions } = SHIFT, out = [];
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
    const have = new Set(SHIFT.ms.map((m) => m.id));
    const add = others.filter((o) => !have.has(o.id)).map((o) => MATCH['match:' + o.id] || { id: o.id, version: o.version, code: o.code, kind: 'match' });
    previewShiftOnGrid(SHIFT.ms.concat(add), SHIFT.minutes, false, SHIFT.base);
  }
  function leaveFlagged(ms) {
    const drop = new Set(ms.map((m) => m.id));
    previewShiftOnGrid(SHIFT.ms.filter((m) => !drop.has(m.id)), SHIFT.minutes, false, SHIFT.base);
  }
  function pullColliding() {
    if (SHIFT) previewShiftOnGrid(SHIFT.ms, SHIFT.minutes, true, SHIFT.base);
  }
  function drawShiftGhosts() {
    $$('.cal2-shiftghost').forEach((x) => x.remove());
    const keys = new Set(SHIFT ? SHIFT.ms.map(mkey) : []);
    $$('[data-key]').forEach((el) => el.classList.toggle('cal2-shifting', keys.has(el.dataset.key)));
    if (!SHIFT || !G) return;
    const shifted = new Map(SHIFT.ms.map((m) => [mkey(m), m]));
    // One outline per card on the grid, in the card's column (Show by People or Team has a
    // copy per person or team), on the day and at the time Apply saves: a shift can cross midnight.
    for (const card of $$('.cal2-dbody .cal2-card[data-key]')) {
      const m = shifted.get(card.dataset.key);
      if (!m) continue;
      const total = m.start + SHIFT.minutes, days = Math.floor(total / 1440), s = total - days * 1440;
      const body = $('.cal2-dbody[data-day="' + plusDays(card.closest('.cal2-dbody').dataset.day, days) + '"]');
      if (!body) continue;
      const lv = SHIFT.levels[m.id] || 'ok';
      body.append(h('div', {
        class: 'cal2-ghost cal2-ghost-one cal2-shiftghost ' + (lv === 'red' ? 'bad' : lv === 'amber' ? 'warn' : 'ok'),
        style: 'left:' + card.style.left + ';width:' + card.style.width + ';top:' + Y(s) + 'px;height:' + m.dur * PXM + 'px',
        title: (m.code || '') + ' ' + hhmm(m.start) + ' → ' + hhmm(s),
      }, hhmm(s) + ' ' + (m.code || '')));
    }
  }
  function endShiftPreview() {
    SHIFT = null;
    $('[data-shift-bar]').hidden = true;
    drawShiftGhosts();
  }
  async function applyShift() {
    if (!SHIFT) return;
    const { ms, minutes } = SHIFT;
    endShiftPreview();
    await shiftSelection(ms, minutes);
  }

  /* ---- the unplaced tray ---- */
  /* Dropping a placed match or run on the tray (or a match on the fixtures box of the stage page) takes it off the calendar. */
  function unplace(m) {
    if (m.kind === 'run') return write(D.urls.unplace, { kind: 'run', id: m.id, version: m.version });
    return write(D.urls.unplace, { match: m.id, version: m.version, stage: STAGE });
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
    const waiting = D.unplaced.filter((m) => m.edit && matchState(m) !== 'hide');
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
    return h('a', { href: m.url + next, draggable: 'false', title: 'Open ' + m.code }, text);
  }
  function trayItem(m) {
    // A match here selects like a card (its panel then offers Schedule automatically).
    const key = m.kind === 'match' ? mkey(m) : null;
    const el = h('li', { class: 'cal2-tm' + (key && S.sel.has(key) ? ' sel' : ''), draggable: 'true', tabindex: '0', 'data-key': key, style: '--lh:' + hue(m), title: key ? 'Click to select; drag onto the calendar' : 'Drag onto the calendar' },
      ...(m.kind === 'run' ? [h('b', {}, m.home), ' · ', trayCode(m, false)] : [trayCode(m, true), ' ', m.home + ' - ' + m.away]));
    if (key) wireItem(el, key, null, false);
    el.addEventListener('dragstart', (x) => startDrag(x, { kind: 'match', obj: Object.assign({ day: null, start: null, table: null }, m), grab: 0, dur: m.dur, key: mkey(m) }, el));
    el.addEventListener('dragend', endDrag);
    return el;
  }

  /* ---- filters, toggles, list view ---- */
  function renderChips() {
    $('[data-team-summary]').textContent = 'Teams: ' + (S.teams.size ? S.teams.size + ' highlighted' : 'all');
    const lc = $('[data-league-summary]');
    if (lc) {
      const shown = D.leagues.filter((l) => worst([chip('d:' + l.discipline), chip('l:' + l.id)]) === 'show');
      lc.textContent = 'Leagues: ' + (shown.length === D.leagues.length ? 'all'
        : shown.length <= 2 && shown.length ? shown.map((l) => l.abbrev).join(', ') : shown.length + ' of ' + D.leagues.length);
    }
    const rc = $('[data-round-summary]');
    if (rc) rc.textContent = 'Rounds: ' + (S.rounds.size ? S.rounds.size + ' picked' : 'all');
    const fc = $('[data-field-type-summary]');
    if (fc) {
      const names = D.fieldTypes.filter((t) => S.fieldTypes.has(t.code)).map((t) => t.name);
      fc.textContent = 'Field types: ' + (!names.length ? 'all' : names.length <= 2 ? names.join(', ') : names.length + ' of ' + D.fieldTypes.length);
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
    if (picked.size && picked.size < D.leagues.length) {
      // A discipline with no league picked gets its own chip as well: its calendar items scoped to
      // the whole discipline (no teams yet, early planning) follow that chip.
      for (const d of D.disciplines) {
        if (!D.leagues.some((l) => l.discipline === d.key && picked.has(l.id))) S.chips['d:' + d.key] = others;
      }
      for (const l of D.leagues) if (!picked.has(l.id) && !S.chips['d:' + l.discipline]) S.chips['l:' + l.id] = others;
    }
    filtered();
  }
  function applyList() {
    for (const li of $$('[data-item]')) {
      const it = li.dataset.item.startsWith('event:') ? EVENT[li.dataset.item.slice(6)] : MATCH[li.dataset.item];
      if (!it) continue;
      const st = itemState(it);
      li.hidden = st === 'hide'; li.classList.toggle('is-grey', st === 'grey'); li.dataset.state = st;
      li.classList.toggle('flash', FLASH.has(li.dataset.item));
    }
    for (const day of $$('[data-list-day]')) {
      const rows = $$('[data-item]', day);
      const shown = rows.filter((r) => !r.hidden).length;
      day.hidden = (S.day !== 'tour' && day.dataset.listDay !== S.day)
        || (rows.length > 0 && shown === 0 && S.teams.size + Object.keys(S.chips).length + S.pub.size + S.fieldTypes.size > 0);
    }
  }
  function counts() { // a copy in a person's or team's column counts once, as the item it shows
    const ms = realMatches().filter((m) => m.day && matchState(m) !== 'hide').length;
    const es = realEvents().filter((e) => eventState(e) !== 'hide').length;
    if (VENUE) {
      const n = sliceTables().length;
      $('[data-count]').textContent = n + ' location' + (n === 1 ? '' : 's') + ' · ' + es + ' calendar item' + (es === 1 ? '' : 's') + ' shown';
      return;
    }
    $('[data-count]').textContent = ms + ' match' + (ms === 1 ? '' : 'es') + ' · ' + es + ' calendar item' + (es === 1 ? '' : 's') + ' shown';
  }
  function setLevel(level) { S.level = level; renderAll(); }
  function renderAll() {
    if (WINDOW) { renderGrid(); return; }
    $$('[data-view-btn]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.viewBtn === S.view ? 'true' : 'false'));
    if (RO) {
      const empty = !D.matches.length && !D.events.length;
      host().hidden = empty || S.view !== 'calendar';
      $('[data-list-host]').hidden = empty || S.view !== 'list';
      applyList();
      if (!host().hidden) renderGrid();
      return;
    }
    $$('[data-level-btn]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.levelBtn === S.level ? 'true' : 'false'));
    $$('[data-calendar-only]').forEach((x) => { x.hidden = S.view !== 'calendar'; });
    pickSet('[data-by-select]', D.by || 'location');
    const paintBtn = $('[data-paint-btn]');
    if (paintBtn && !D.canPaint) paintBtn.hidden = true; // People: the referees' hours; Team: none
    host().hidden = S.view !== 'calendar';
    $('[data-list-host]').hidden = S.view !== 'list';
    syncUrl(); // first: the tray's form links carry the page's current address back (next)
    renderChips(); counts(); renderTray(); applyList();
    if (S.view === 'calendar') renderGrid();
    refreshSel();
  }

  /* Show by Team takes its columns from the filters: the server builds them again. */
  function filtered() {
    if (D.by === 'team') { syncUrl(); reload(); } else renderAll();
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
    const it = key.startsWith('event:') ? EVENT[key.slice(6)] : MATCH[key];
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
    FLASH = new Set(keys);
    const timed = keys.filter(whenOf).sort((a, b) => (whenOf(a) < whenOf(b) ? -1 : whenOf(a) > whenOf(b) ? 1 : 0));
    const first = keys.includes(focus) ? focus : timed[0] || keys[0];
    const day = whenOf(first).slice(0, 10);
    if (S.day !== 'tour' && day && D.days.some((d) => d.date === day)) { S.day = day; syncDaySelect(); }
    renderAll();
    const el = S.view === 'list' ? $('[data-item="' + first + '"]') : $('[data-calendar-host] [data-key="' + first + '"]');
    if (el) el.scrollIntoView({ block: 'center', inline: 'center' });
    setTimeout(() => { FLASH = new Set(); $$('.flash').forEach((x) => x.classList.remove('flash')); }, 3000);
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
        if (el.clientWidth !== gridW && S.view === 'calendar' && !el.hidden && !S.drag) renderGrid();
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
      toast('Grid size reset to the default', 'ok');
    });
  }
  /* The placed matches and runs of the selection that may be taken off the calendar. */
  const unplaceable = () => selection().filter((s) => (s.kind === 'match' || s.kind === 'run') && s.item.edit && s.item.day);
  async function unplaceSelected() {
    for (const s of unplaceable()) if (!(await unplace(s.item))) break;
  }

  function wire() {
    const showList = $('.cal2-shows [data-picklist]');
    if (showList) { showList.addEventListener('picklist:change', showFromList); showSummary(); }
    $$('[data-view-btn]').forEach((b) => b.addEventListener('click', () => { if (S.view === b.dataset.viewBtn) return; pushNav(); S.view = b.dataset.viewBtn; renderAll(); }));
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
      const pick = (x) => { const li = x.target.closest('[data-item]'); if (li) openInfo(li.dataset.item, li); };
      list.addEventListener('click', pick);
      list.addEventListener('keydown', (x) => { if (x.key === 'Enter' || x.key === ' ') { x.preventDefault(); pick(x); } });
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
      if (D.canPaint && new URLSearchParams(location.search).has('painting')) setPaint(true);
    }
    $('[data-shift-btn]').addEventListener('click', openShift);
    $('[data-shift-apply]').addEventListener('click', applyShift);
    $('[data-shift-cancel]').addEventListener('click', endShiftPreview);
    $('[data-shift-pull]').addEventListener('click', pullColliding);
    $('[data-unplace-btn]').addEventListener('click', unplaceSelected);
    const bySelect = $('[data-by-select]');
    if (bySelect) bySelect.addEventListener('change', (e) => {
      const by = pickOf('[data-by-select]');
      if (e.target.type !== 'radio' || by === (D.by || 'location')) return;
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
      if (SHIFT && !document.querySelector('dialog[open]')) endShiftPreview();
    });
  }

  /* ---- the step 8 hook ---- */
  window.RCJCalendar = {
    addBulkAction(def) {
      bulk.push(def);
      const btn = h('button', { type: 'button', class: 'btn btn-sm', 'data-bulk': def.id, disabled: true }, def.label);
      btn.addEventListener('click', () => def.run(selection()));
      $('[data-bulk-actions]').append(' ', btn);
      refreshSel();
    },
    selection, reload, data: () => D, stage: STAGE, unplace,
    // Snapshot the same filters and columns as the grid when Print / Export opens.
    exportView: () => ({
      data: D, day: S.day, view: S.view, tables: sliceTables(), hhmm, itemState,
      leagues: D.leagues.filter((l) => chip('d:' + l.discipline) === 'show' && chip('l:' + l.id) === 'show'),
    }),
    /* The Add events screen's proposed layer (P-C16). */
    setProposed(items) { PROP.items = items.map((i) => Object.assign({ tables: [], level: 'ok', reasons: [] }, i)); if (S.view === 'calendar') renderGrid(); },
    proposed: () => PROP.items.map((i) => Object.assign({}, i)),
    showDay(date) { if (S.day !== 'tour' && date && D.days.some((d) => d.date === date)) { S.day = date; syncDaySelect(); renderAll(); } },
    /* The small calendar (mini_calendar.js): show {day, days?, from, to, tables, lane} (``days``:
       several days side by side); other days' data comes from the data endpoint first. */
    setWindow(w) {
      WIN = w; S.day = w.day;
      if (D.window && D.window !== winDays().join(',')) { reload(); return; }
      index(); renderAll();
    },
    /* The stage page's fixture cards start a drag of a match (placed or not) onto the grid. */
    dragMatch(e, key, el) {
      const m = MATCH[key];
      if (!m || !m.edit) { e.preventDefault(); return; }
      startDrag(e, { kind: 'match', obj: Object.assign({ day: null, start: null, table: null }, m), grab: 0, dur: m.dur, key }, el);
    },
    dragging: () => (S.drag && S.drag.kind === 'match' ? S.drag.obj : null),
    endDrag,
    match: (key) => MATCH[key] || null,
    setSelected(key, on) { on ? S.sel.add(key) : S.sel.delete(key); refreshSel(); },
    isSelected: (key) => S.sel.has(key),
    state: (key) => (MATCH[key] ? matchState(MATCH[key]) : null),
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
      go.replaceChildren('Publish', ...(n ? [' ', h('span', { class: 'cal2-badge' }, String(n))] : []), ' ', h('span', { class: 'cal2-caret', 'aria-hidden': 'true' }, '\u25BE'));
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
    const names = (list) => (list.length > 8 ? list.slice(0, 8).map((s) => s.item.code || s.item.name).join(', ') + ` and ${list.length - 8} more`
      : list.map((s) => s.item.code || s.item.name).join(', '));
    const warning = (action) => {
      const sel = picked(), live = sel.filter((s) => s.item.pub !== 'internal' && s.item.pub !== 'draft');
      if (action === 'unpublish' && live.length) {
        return `Unpublish ${names(live)}? Teams and the public no longer see ${live.length === 1 ? 'it' : 'them'} and the published version is dropped.`;
      }
      return '';
    };
    $$('[data-pub-verb]', menu).forEach((b) => b.addEventListener('click', () => {
      const selected = picked(), action = b.dataset.pubVerb;
      open(false);
      if (action === 'publish') { openPublishPopup(selected); return; }
      const ask = warning(action);
      const label = selected.length === 1 ? 'Unpublish it' : 'Unpublish them';
      if (ask && window.rcjConfirm) window.rcjConfirm(ask, () => run(action, selected), label, { anchor: go }); else run(action, selected);
    }));
    /* MAIL-C a: the pop-up on top of the calendar. What starts too soon for the batching window
       is listed red with a slice of the tables around it; three buttons say who is told, when. */
    async function openPublishPopup(sel) {
      if (!sel.length) return;
      let info;
      try {
        const q = await fetch(D.urls.publishPreview + '?items=' + sel.map((x) => x.key).join(','), { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        const r = { status: q.status, json: await q.json().catch(() => ({})) };
        if (!(r.status === 200 && r.json.ok)) { toast((r.json.errors && r.json.errors.join(' ')) || r.json.error || 'That did not work.', 'bad'); return; }
        info = r.json;
      } catch (err) { toast('Could not reach the server. Nothing was changed; try again.', 'bad'); return; }
      if (!info.items.length) { toast('Nothing to publish: the selected items are published and unchanged.', 'ok'); return; }
      // PB-01: an item without a location is a warning, never a refusal.
      const noPlace = info.items.map((i) => i.no_location).filter(Boolean);
      if (noPlace.length && !(await ask(noPlace, { button: 'Publish without location' })).ok) return;
      const dlg = $('#cal2-publish');
      const urgent = info.items.filter((i) => i.urgent), others = info.items.filter((i) => !i.urgent);
      $('[data-pub-title]').textContent = 'Publish ' + info.items.length + ' ' + (info.items.length === 1 ? 'item' : 'items');
      $('[data-pub-warning]').hidden = !urgent.length;
      // A match is named with its matchup as the public will see it once published (PB-018).
      const named = (i) => i.code + (i.public ? ' (' + i.public + ')' : '');
      $('[data-pub-urgent]').replaceChildren(...urgent.map((i) => h('li', {},
        named(i) + ' ' + i.what + (i.start ? ' (' + i.start + ')' : '') + ' and starts in ' + i.minutes + ' minutes, within your ' + info.warning_minutes + '-minute warning time.')));
      $('[data-pub-others]').replaceChildren(...others.map((i) => h('li', {}, named(i) + ' ' + i.what + '.')));
      $('[data-pub-note]').textContent = urgent.length
        ? 'Waiting for batching holds the notice until the end of the batching window, which may be after these start.'
        : 'Teams and followers are told in one notice per person once the batching window ends, unless you choose otherwise.';
      if (info.notify) $('[data-pub-note]').textContent += ' This notifies about ' + info.notify.addresses + ' address' + (info.notify.addresses === 1 ? '' : 'es') + ' (' + info.notify.teams + ' team' + (info.notify.teams === 1 ? '' : 's') + (info.notify.staff ? ', ' + info.notify.staff + ' running ' + (info.notify.staff === 1 ? 'it' : 'them') : '') + ').';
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
      const ms = hot.filter((i) => i.kind !== 'event').map((i) => MATCH['match:' + i.id]).filter((m) => m && m.table != null);
      box.replaceChildren();
      box.hidden = !ms.length;
      if (!ms.length) return;
      const day = ms[0].day, from = Math.max(0, Math.min(...ms.map((m) => m.start)) - 60), to = Math.max(...ms.map((m) => m.start + m.dur)) + 60;
      const tables = [...new Set(ms.map((m) => m.table))];
      const hotIds = new Set(ms.map((m) => m.id));
      const span = Math.max(to - from, 60);
      for (const t of tables) {
        const row = h('div', { class: 'cal2-pubrow' }, h('span', { class: 'cal2-pubname' }, (TBL[t] && TBL[t].name) || 'Field'));
        const track = h('div', { class: 'cal2-pubtrack', role: 'img', 'aria-label': 'Matches on this field from ' + hhmm(from) + ' to ' + hhmm(to) });
        for (const m of Object.values(MATCH)) {
          if (m.table !== t || m.day !== day || m.start + m.dur <= from || m.start >= to) continue;
          track.append(h('div', { class: 'cal2-pubm' + (hotIds.has(m.id) ? ' hot' : ''), title: m.code + ' ' + hhmm(m.start),
            style: 'left:' + ((m.start - from) / span * 100) + '%;width:' + (m.dur / span * 100) + '%' }, m.code.split(':').pop()));
        }
        row.append(track); box.append(row);
      }
      box.append(h('div', { class: 'cal2-small cal2-muted' }, hhmm(from) + ' to ' + hhmm(to) + ', the highlighted matches are the ones being published.'));
    }
    const run = async (action, selected, notice) => {
      const items = selected.map((s) => ({ kind: s.kind, id: s.id }));
      if (!items.length) return;
      go.disabled = true;
      try {
        const r = await post(D.urls.publish, Object.assign({ verb: action, items, tokens: Object.fromEntries(selected.map((s) => [s.key, s.item.token])) }, notice ? { notice } : {}));
        if (r.status === 200 && r.json.ok) { toast(r.json.message || 'Saved', 'ok'); await reload(); }
        else toast((r.json.errors && r.json.errors.join(' ')) || r.json.error || 'That did not work.', 'bad');
      } catch (err) {
        // A dropped connection must not leave the button dead.
        toast('Could not reach the server. Nothing was changed; try again.', 'bad');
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
      const day = m.day && (D.days.find((d) => d.date === m.day) || { full: m.day }).full;
      $('[data-mp-where]', box).textContent = m.day
        ? day + ', ' + hhmm(m.start) + '–' + hhmm(m.start + m.dur) + ' · ' + fieldName(m.table)
        : 'Not on the calendar yet: drag it from Matches without a time onto a field and a time.';
      pickSet('[data-mp-importance]', m.importance);
      auto.hidden = !m.auto;
      // Its stored length; empty follows the league's slot (shown as the placeholder). A match
      // without a time gets one by being placed first.
      length.value = m.ownLength ? m.dur : '';
      length.placeholder = String((LG[m.league] || {}).slot || '');
      length.disabled = !m.day;
    }
    $('[data-mp-importance]', box).addEventListener('change', async (e) => {
      const value = pickOf('[data-mp-importance]');
      if (e.target.type !== 'radio' || !shown || value === shown.importance) return;
      if (!(await write(D.urls.importance, { match: shown.id, version: shown.version, importance: value })) && shown) pickSet('[data-mp-importance]', shown.importance);
    });
    length.addEventListener('change', async () => {
      const m = shown;
      if (!m || !m.day) return;
      const raw = length.value.trim(), minutes = Number(raw);
      if (raw && (!Number.isInteger(minutes) || minutes < 5 || minutes > 1440 || minutes % 5)) {
        toast('Give the length in 5-minute steps, for example 40 or 60.', 'bad');
        length.value = m.ownLength ? m.dur : '';
        return;
      }
      if (raw ? m.ownLength && minutes === m.dur : !m.ownLength) return;
      const ok = await write(D.urls.move, { match: m.id, version: m.version, start: m.day + 'T' + hhmm(m.start), table: m.table,
        faded: matchState(m) === 'grey', stage: STAGE, length: raw ? minutes : 'league' });
      if (!ok && shown) length.value = shown.ownLength ? shown.dur : '';
    });
    async function schedule(confirm) {
      if (!shown) return;
      const asked = { id: shown.id, version: shown.version };
      hideNotice(); auto.disabled = true;
      try {
        const r = await post(D.urls.resolve, { match: asked.id, version: asked.version, confirm: confirm ? { kinds: confirm.kinds, strong: confirm.strong } : {} });
        const j = r.json;
        if (r.status === 200 && j.ok) { toast(j.message || 'Saved', 'ok'); await reload(); return; }
        if (r.status === 409 && j.needs_confirm) {
          // The selection moved on while it asked: the question no longer fits what the panel shows.
          if (!shown || shown.id !== asked.id || shown.version !== asked.version) return;
          pending = { ...asked, kinds: j.kinds || [], strong: !!j.strong };
          notice.classList.toggle('alert-danger', pending.strong); notice.classList.toggle('alert-warning', !pending.strong);
          anyway.classList.toggle('btn-danger', pending.strong); anyway.classList.toggle('btn-primary', !pending.strong);
          $('[data-mp-notice-title]', box).textContent = pending.strong ? 'This needs a stronger confirmation' : 'This needs your confirmation';
          $('[data-mp-lines]', box).replaceChildren(...(j.warnings || []).map((t) => h('li', {}, t)));
          notice.hidden = false; anyway.focus();
          return;
        }
        if (r.status === 423 || j.reason === 'archived') { toast(ARCHIVED, 'bad'); await reload(); return; }
        toast(j.message || (j.errors && j.errors.join(' ')) || j.error || 'That did not work.', 'bad');
        if (j.stale) await reload();
      } catch (err) {
        toast('Could not reach the server. Nothing was changed; try again.', 'bad');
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
  if (FOCUS && MATCH[FOCUS]) {
    const m = MATCH[FOCUS];
    S.sel.add(FOCUS); S.anchor = FOCUS;
    if (m.day && S.day !== 'tour' && D.days.some((d) => d.date === m.day)) { S.day = m.day; syncDaySelect(); }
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
    if (SLICE.paint && D.canPaint && $('[data-paint-btn]')) setPaint(true);
  }
  if (RO) {
    if (matchMedia('(max-width: 600px)').matches) S.view = 'list'; // a phone: the day as a list
    reload(new URLSearchParams()).then((ok) => {
      $('[data-export-open]').disabled = !ok;
      const note = $('[data-ro-note]');
      note.textContent = ok === false ? 'The calendar could not be loaded. Reload the page to try again.'
        : !D.matches.length && !D.events.length ? 'Nothing is published yet.' : '';
      note.hidden = !note.textContent;
    });
  } else if (!(REVIEW && review(REVIEW.focus))) {
    renderAll();
    const el = FOCUS && MATCH[FOCUS] && ($('[data-key="' + FOCUS + '"]') || $('[data-item="' + FOCUS + '"]'));
    if (el) el.scrollIntoView({ block: 'center', inline: 'center' });
  }
})();
