/* The tournament calendar: days by tables, an Events lane, league and team filters (pick lists),
 * drag and drop, group blocks, selection and a list view. Vanilla JS, no libraries.
 *
 * The page gives it one JSON dataset (#cal-data, see core/calendar/page.py) and the first state
 * (#cal-state). Every write is a POST to a server endpoint (core/views/calendar_*_api.py), which
 * runs the schedule checks, the archive lock and the audit log; the calendar only asks, shows what
 * the server says (amber, red, swap) and sends the confirmation back. The filter rules mirror
 * core/calendar/filters.py: keep the two in step.
 *
 * Four files, loaded in this order (templates/calendar/_scripts.html):
 *   calendar_core.js  this file: the data and its indexes, the filters, the address, the
 *                     questions and writes, reload, the columns' geometry, a card's words
 *   calendar_grid.js  drawing the grid, the selection, the Reminders panel
 *   calendar_drag.js  drag and drop, drawing an item, the open and closed times, the shift preview
 *   calendar_app.js   the tray, the toolbar, window.RCJCalendar, Publish, the match panel, the start
 *
 * They share one object, C (window.RCJCalendarParts while they load). Each file puts on it what
 * another file uses. A value that is assigned again while the page runs is read and written
 * as C.<name> everywhere, never copied into a local name: C.D (the dataset; reload() replaces
 * it), C.LG, C.TEAM, C.TBL, C.MATCH and C.EVENT (its indexes), C.WIN, C.PXM, C.LW, C.G, C.gridW,
 * C.FLASH, C.SHIFT, C.LISTED and C.LOADING. What never changes (constants, functions, S, PROP,
 * REM) a later file takes from C once, at its top; what a later file declares is reached as
 * C.<name> when it is used.
 */
(() => {
  'use strict';
  const root = document.getElementById('cal-app');
  if (!root) return;
  // What the calendar's files share (see the top of this file).
  const C = {};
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
  C.PXM = PXM_BASE; // Hours mode can zoom in 3 times
  const CSRF = root.dataset.csrf;
  C.D = JSON.parse(document.getElementById('cal-data').textContent);
  const INIT = JSON.parse(document.getElementById('cal-state').textContent);
  /* The publish state in words (V8-16): the colour or pattern alone is not enough. The page gives
     core.publish.state.STATE_LABELS ({% publish_words %}); a match's never-published state is
     'internal'. Published and unchanged, what every read-only calendar shows, goes without saying. */
  const PUB_LABELS = JSON.parse(document.getElementById('publish-words').textContent);
  const PUB_WORDS = { draft: PUB_LABELS.draft.toLowerCase(), internal: PUB_LABELS.draft.toLowerCase(), changed: PUB_LABELS.changed.toLowerCase() };
  C.WIN = WINDOW ? INIT.window : null;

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
  // The list's rows are in the page and match C.D. They come only while the list is shown; every
  // reload of the grid drops them, and switching to the list asks for them (loadList).
  C.LISTED = !RO && S.view === 'list';
  C.FLASH = new Set(); // the keys blinking after "Review on the calendar"
  const bulk = [];

  const pad = (n) => String(n).padStart(2, '0');
  const hhmm = (m) => pad(Math.floor(m / 60)) + ':' + pad(m % 60);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const h = window.rcj.el;
  const fill = (text, values) => interpolate(text, values, true);

  /* ---- data indexes ---- */
  // C.LG, C.TEAM, C.TBL, C.MATCH, C.EVENT: set by index(), again after every reload
  const byId = (rows) => Object.fromEntries(rows.map((r) => [r.id, r]));
  function index() {
    // Show by People/Team draws copies of the items; selecting, the list, publishing, tokens and
    // the filters work on the real ones (D.base).
    C.LG = byId(C.D.leagues); C.TEAM = byId(C.D.teams); C.TBL = byId(C.D.tables.concat(S.newCols ? S.newCols.tables : [])); C.EVENT = byId(C.D.events.concat(realEvents()));
    C.MATCH = {};
    for (const m of realMatches()) C.MATCH[m.kind + ':' + m.id] = m;
    if (C.WIN) { C.D.from = C.WIN.from; C.D.to = C.WIN.to; } // the small calendar draws its window only
  }
  function realMatches() { return C.D.base ? C.D.base.matches : C.D.matches.concat(C.D.unplaced || []); }
  function realEvents() { return C.D.base ? C.D.base.events : C.D.events; }
  // A location's name; by Team or People the columns are not locations, the real ones are in D.base.
  function fieldName(id) {
    const t = (C.D.base && C.D.base.tables ? C.D.base.tables : C.D.tables).find((x) => x.id === id);
    return t ? t.name : '';
  }
  index();
  const mkey = (m) => m.kind + ':' + m.id;
  // The date ``n`` days after the date ``iso`` ("YYYY-MM-DD").
  const plusDays = (iso, n) => { const d = new Date(iso + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
  const realKey = (m) => m.copyOf || mkey(m); // a copy (People/Team view) stands for its real item
  const hue = (m) => (C.LG[m.league] ? C.LG[m.league].hue : 0);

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
    : worst([pubState(m), !C.LG[m.league] ? 'show'
    : STAGE != null && m.stage !== STAGE ? 'grey'
    : stateOf(C.LG[m.league].discipline, m.league, [m.homeTeam, m.awayTeam].filter(Boolean))]));
  /* The Field types filter (core.calendar.filters.field_state): hidden when none of the item's
     locations has a picked type; one without a location stays, a room has no type. A copy in a
     person's or team's column is judged as the item it shows. */
  function fieldState(it) {
    if (!S.fieldTypes.size) return 'show';
    const k = it.copyOf;
    const real = (k && (k.startsWith('event:') ? C.EVENT[k.slice(6)] : C.MATCH[k])) || it;
    const ids = (real.locations || [real.table]).filter((id) => id != null);
    return !ids.length || ids.some((id) => S.fieldTypes.has(C.D.locationTypes[id])) ? 'show' : 'hide';
  }
  function covered(scope) {
    return C.D.teams.filter((t) => scope.teams.includes(t.id) || scope.leagues.includes(t.league) ||
      scope.disciplines.includes(C.LG[t.league].discipline));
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
    if (teams.length) return best(teams.map((t) => stateOf(C.LG[t.league].discipline, t.league, [t.id])));
    const found = sc.leagues.filter((id) => C.LG[id]).map((id) => stateOf(C.LG[id].discipline, id, []))
      .concat(sc.disciplines.map((d) => stateOf(d, null, [])));
    return found.length ? best(found) : 'show';
  }
  const itemState = (it) => (it.scope ? eventState(it) : matchState(it));
  function selLeague() {
    const shown = C.D.leagues.filter((l) => worst([chip('d:' + l.discipline), chip('l:' + l.id)]) === 'show');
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
  const moveGrid = (m, day) => (m.kind === 'run' ? { step: 5, anchor: m.start ?? 0 } : gridFor(C.LG[m.league], day));

  /* ---- state in the URL ---- */
  /* The query keys the server reads for Show by (core/views/calendar.py show_by). */
  const BY_KEYS = { people: ['by', 'mode', 'league', 'experience', 'q', 'referee'], team: ['by'] };
  function syncUrl() {
    if (EMBED || WINDOW || RO) return; // an embed keeps its state to itself; the page owns the URL
    const p = new URLSearchParams();
    const current = new URLSearchParams(location.search);
    for (const key of BY_KEYS[C.D.by] || []) {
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
      const b = h('button', { type: 'button', class: 'btn btn-sm cal2-undo' }, pgettext('button', 'Undo'));
      b.addEventListener('click', () => { t.hidden = true; undo(); });
      t.append(' \u00b7 ', b);
    }
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, undo ? 15000 : type === 'bad' ? 6000 : 2500);
  }
  function showLatest() {
    const t = $('[data-toast]');
    t.append(' ', h('a', { href: location.href, target: '_blank', rel: 'noopener', class: 'alert-link' }, gettext('Open latest version in a new tab')));
  }
  /* Every question goes through the one dialog (rcj.dialog, static/js/rcj.js). This keeps the
     calendar's call shape: ask(lines, {title, button, cancel, strong, neutral, silence, published,
     tick, select}) -> {ok, silence, published, value, tick}. */
  function ask(lines, o) {
    const ticks = [];
    if (o.published) ticks.push({ key: 'published', required: true, label: fill(ngettext("Yes, this one is published; it becomes '%(state)s' and the teams are told at Publish", "Yes, these %(n)s are published; they become '%(state)s' and the teams are told at Publish", o.published), { n: o.published, state: PUB_WORDS.changed }) });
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
    try { json = await r.json(); } catch (e) { json = { error: fill(gettext('The server answered %(status)s.'), { status: r.status }) }; }
    return { status: r.status, json };
  }
  const ARCHIVED = gettext('This tournament has been archived, so the calendar is read-only now. Nothing was changed.');
  /* Send a write; answer 409 "needs_confirm" with the dialog, then send it again confirmed. Answers
     {ok, reload, cancelled}: ``reload`` when the page's data is out of date now (write reads it
     again; several writes in a row do so once, at their end). */
  async function submit(url, payload) {
    let confirm = {};
    for (let round = 0; round < 6; round++) {
      const r = await post(url, Object.assign({}, payload, { confirm }));
      if (r.status === 200 && r.json.ok) { toast(r.json.message || gettext('Saved'), 'ok'); return { ok: true, reload: true }; }
      const j = r.json;
      if (r.status === 409 && j.needs_confirm) {
        const quiet = j.swap && !j.strong && !j.faded && j.warnings.length === 1 && rcj.dialog.isSuppressed('swap');
        let ok = quiet;
        if (!quiet) {
          const neutral = j.swap && !j.strong && !j.faded && j.warnings.length === 1;
          const res = await ask(j.warnings, {
            strong: j.strong, neutral, silence: neutral ? 'swap' : null,
            title: j.strong ? gettext('Needs confirmation') : j.swap ? gettext('Swap these matches?') : j.referees ? gettext('Remove the referees?') : gettext('Schedule it anyway?'),
            button: j.swap && neutral ? gettext('Swap') : j.swap && !j.strong ? gettext('Swap anyway')
              : j.strong && j.referees != null ? gettext('Unschedule anyway')
                : !j.strong && j.referees ? gettext('Unschedule and remove referees') : gettext('Schedule it anyway'),
          });
          ok = res.ok;
        }
        if (!ok) return { ok: false, reload: false, cancelled: true };
        confirm = {
          kinds: j.kinds || [], strong: !!j.strong, accepted: j.accepted || [], faded: !!j.faded, swap: !!j.swap,
          referees: j.referees != null ? j.referees : confirm.referees, leagues: !!j.leagues || !!confirm.leagues, overlaps: !!j.overlaps || !!confirm.overlaps,
        };
        continue;
      }
      if (r.status === 423 || j.reason === 'archived') {
        toast(ARCHIVED, 'bad');
        return { ok: false, reload: true };
      }
      toast(j.message || (j.errors && j.errors.join(' ')) || j.error || gettext('That did not work.'), 'bad');
      if (j.stale) showLatest();
      return { ok: false, reload: !!j.stale };
    }
    return { ok: false, reload: false };
  }
  async function write(url, payload) {
    const done = await submit(url, payload);
    if (done.reload) await reload();
    return done.ok;
  }
  /* The page's data again, from the data endpoint with the page's query (Show by, its filters)
     or with ``query`` (an in-place change of Show by: the URL follows only once it arrived, with
     ``push`` a new history entry). ``rowsOnly``: only the list's rows are missing and nothing was
     edited, so an open shift preview stays. Answers true when the data came, false when it did
     not, and null for an answer overtaken by a newer request (ignored). */
  let reloads = 0;
  C.LOADING = false; // a reload is on its way
  // The clash notices above the Calendar page ({% clash_notices %}): filled again with the data.
  // A stage page's embed leaves them to its page (stage_fixtures.js: that stage's notices only).
  const NOTICES = STAGE == null && !WINDOW ? document.querySelector('[data-clash-host]') : null;
  async function reload(query = null, push = false, rowsOnly = false) {
    const mine = ++reloads, view = S.view, list = $('[data-list-host]');
    C.LOADING = true;
    if (list && view !== 'list') { C.LISTED = false; list.replaceChildren(); }
    // The small calendar asks for its days' cut (core.calendar.page.window_only); a read-only one
    // is no part of the page's query.
    const q = query || new URLSearchParams(WINDOW ? { window: winDays().join(',') } : RO ? '' : location.search);
    let ok = false, fresh = null;
    try {
      const url = new URL(C.D.urls.data, location.href);
      q.forEach((v, k) => url.searchParams.append(k, v));
      url.searchParams.set('next', location.pathname + '?' + q.toString());
      if (!WINDOW) url.searchParams.set('view', view);
      if (NOTICES) url.searchParams.set('notices', '1');
      const r = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (r.status === 401) { rcj.api.signIn(await r.json()); return null; }
      // Any other HTML answer (a proxy's page) is a failure too.
      if (r.ok && (r.headers.get('Content-Type') || '').includes('json')) { fresh = await r.json(); ok = true; }
    } catch (e) { /* keep what we have */ } finally { if (mine === reloads) C.LOADING = false; }
    if (mine !== reloads) return null;
    if (ok) {
      C.D = { urls: C.D.urls, ...fresh }; // the read-only feed names no urls: the page's stay
      if (query && !WINDOW && !RO) {
        try { history[push ? 'pushState' : 'replaceState'](null, '', location.pathname + '?' + query.toString()); } catch (e) { /* ignore */ }
      }
      if (list && typeof C.D.list_html === 'string') { list.innerHTML = C.D.list_html; C.LISTED = true; }
      const bar = $('[data-by-bar]');
      if (bar && typeof C.D.by_html === 'string') {
        bar.innerHTML = C.D.by_html;
        if (window.RCJPickList) window.RCJPickList.init(bar);
      }
      // The days change with what is on them (a day outside the tournament dates comes and goes).
      const days = $('[data-day-select]');
      if (days && typeof C.D.day_html === 'string') {
        days.innerHTML = C.D.day_html;
        if (window.RCJPickList) window.RCJPickList.init(days);
      }
      if (NOTICES && typeof C.D.notices_html === 'string') NOTICES.innerHTML = C.D.notices_html;
    }
    if (C.SHIFT && !rowsOnly) C.endShiftPreview(); // its items may have changed: preview it again
    index();
    if (ok && !WINDOW && S.day !== 'tour' && !C.D.days.some((d) => d.date === S.day)) {
      // The shown day went (an outside day with nothing left on it): the selected match's day, else the first.
      const known = (day) => C.D.days.some((d) => d.date === day);
      const moved = [...S.sel].map((k) => C.MATCH[k]).find((m) => m && known(m.day));
      S.day = moved ? moved.day : C.D.days.length ? C.D.days[0].date : 'tour';
    }
    if (ok) syncDaySelect();
    for (const k of [...S.sel]) if (!C.MATCH[k] && !(k.startsWith('event:') && C.EVENT[k.slice(6)])) S.sel.delete(k);
    C.renderAll();
    root.dispatchEvent(new CustomEvent('rcj-calendar-reload', { detail: { data: C.D, ok } }));
    C.loadList(view === 'list'); // switched to the list meanwhile, or its rows did not come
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
  const winDays = () => (C.WIN && C.WIN.days ? C.WIN.days : [S.day]); // the small calendar: its days side by side
  const shownDays = () => (S.day === 'tour' ? C.D.days
    : WINDOW ? winDays().map((day) => C.D.days.find((d) => d.date === day) || { date: day, full: day }) // an item outside the tournament's days
      : C.D.days.filter((d) => d.date === S.day));
  const Y = (min) => (min - C.D.from) * C.PXM;
  const LANE = 112; // the Calendar items lane's width when it is shown
  C.LW = 0; // the lane's width in this render: 0 unless an item on the shown days has no column to sit in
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
    if (WINDOW) return C.D.tables.filter((t) => C.WIN.tables.includes(t.id));
    const all = sliced() && SLICE.tables ? C.D.tables.filter((t) => SLICE.tables.includes(t.id)) : C.D.tables;
    if (S.newCols) return all.filter((t) => t.group === S.newCols.group).concat(S.newCols.tables);
    const typed = (t) => !S.fieldTypes.size || C.D.by !== 'location' || S.fieldTypes.has(C.D.locationTypes[t.id]);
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
    if (b) { b.setAttribute('aria-pressed', S.full ? 'true' : 'false'); b.textContent = S.full ? gettext('Back to the slice') : gettext('Full calendar'); }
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
    for (const m of C.D.matches) {
      if (m.table == null || !dates.has(m.day)) continue;
      const st = matchState(m);
      if (st !== 'hide') busy[m.table] = true;
      if (S.level === 'every') (st === 'hide' ? hidden : visible)[m.table] = true;
    }
    const evs = C.D.events.filter((e) => e.segments.some((s) => dates.has(s.day)) && eventState(e) !== 'hide');
    for (const e of evs) for (const t of (e.held || [])) busy[t] = true;
    const shown = sliceTables();
    const coll = (t) => !!hidden[t.id] && !visible[t.id];
    const ids = new Set(shown.filter((t) => !coll(t)).map((t) => t.id));
    if (WINDOW) C.LW = C.WIN.lane ? (shown.length ? LANE : Math.max(LANE, Math.floor((hostW - 60) / days.length))) : 0;
    else {
      const laneOk = !(sliced() && !SLICE.lane);
      C.LW = laneOk && (evs.some((e) => inLane(e, ids)) || C.PROP.items.some((p) => !(p.tables || []).length) || !shown.length) ? LANE : 0;
    }
    // On the Fields & rooms page every column is wide enough for its name: none is "empty".
    const empty = (t) => !VENUE && !busy[t.id] && !S.paint && !C.PROP.items.some((p) => (p.tables || []).includes(t.id));
    const live = shown.filter((t) => !coll(t)), nEmpty = live.filter(empty).length, nFull = live.length - nEmpty;
    const one = days.length === 1, ew = one ? EMPTY_W : 28;
    const avail = (hostW - 50) / days.length - C.LW - (shown.length - live.length) * 12 - nEmpty * ew;
    // The small calendar's and Fields & rooms' few columns fill their box (sideways scrolling only below the minimum).
    const cw = nFull ? clamp(Math.floor(avail / nFull), WINDOW ? 60 : one ? 80 : 38, WINDOW || VENUE ? Infinity : one ? 220 : 120) : 0;
    let x = C.LW, prev = null;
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
  const timeSpan = (a, b) => interpolate(gettext('%(start)s to %(end)s'), { start: hhmm(a), end: hhmm(b) }, true); // spoken: the aria-labels
  const itemName = (name, cancelled) => (cancelled ? interpolate(gettext('%(name)s (cancelled)'), { name }, true) : name);
  const teamName = (id) => (C.TEAM[id] ? C.TEAM[id].name : gettext('a team'));
  function scopeText(sc) {
    if (sc.kind === 'competition') return gettext('Whole tournament');
    const parts = sc.disciplines.map((d) => (C.D.disciplines.find((x) => x.key === d) || { label: d }).label)
      .concat(sc.leagues.filter((i) => C.LG[i]).map((i) => C.LG[i].name))
      .concat(sc.teams.length === 1 ? [teamName(sc.teams[0])]
        : sc.teams.length ? [interpolate(ngettext('%(n)s team', '%(n)s teams', sc.teams.length), { n: sc.teams.length }, true)] : []);
    return parts.join(' + ');
  }
  function badge(e, big) {
    const sc = e.scope;
    const parts = sc.disciplines.map((d) => d.toUpperCase()).concat(sc.leagues.filter((i) => C.LG[i]).map((i) => C.LG[i].abbrev));
    if (sc.teams.length === 1) parts.push(gettext('TEAM'));
    else if (sc.teams.length) parts.push(interpolate(gettext('GROUP %(n)s'), { n: sc.teams.length }, true));
    return h('span', { class: 'cal2-sb k-' + sc.kind + (big ? ' lg' : ''), title: scopeText(sc) }, parts.length ? parts.join('+') : gettext('ALL'));
  }
  const hasLabel = (e, l) => e.scheduling === l;
  const labelClass = (e) => (hasLabel(e, 'avoid') ? ' avoid' : hasLabel(e, 'try') ? ' tta' : ''); // not translated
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
    else if (e.scope.teams.length) { const t = C.TEAM[e.scope.teams[0]]; hh = t ? C.LG[t.league].hue : 20; ss = '55%'; }
    else if (e.scope.leagues.length && C.LG[e.scope.leagues[0]]) { hh = C.LG[e.scope.leagues[0]].hue; ss = '50%'; }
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
    if (sc.teams.length) return sc.teams.map(teamName).join(', ');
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
      for (let i = 0; i < p.missing; i++) out.push(p.names.length || i ? ', ' : '', h('b', { class: 'cal2-q', title: fill(gettext('%(role)s: nobody yet'), { role: p.label }) }, '?'));
    }
    return out.length ? out : null;
  }
  const peopleTitle = (list) => (list || []).filter((p) => p.names.length || p.missing)
    .map((p) => ' · ' + p.label + ': ' + p.names.map((n, i) => (p.marks || {})[i] ? n + ' (! ' + p.marks[i] + ')' : n)
      .concat(Array(p.missing).fill(gettext('? (nobody yet)'))).join(', ')).join('');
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

  // For the other files of the calendar.
  Object.assign(C, {
    root, $, $$, STAGE, EMBED, VENUE, WINDOW, RO, PXM_BASE, CSRF, PUB_WORDS, S, REVIEW, bulk, hhmm, clamp, h, fill, index,
    realMatches, realEvents, fieldName, mkey, plusDays, realKey, hue, worst, chip, matchState, eventState, itemState,
    selLeague, gridFor, snap, moveGrid, BY_KEYS, syncUrl, toast, showLatest, ask, post, ARCHIVED, submit, write, reload,
    pickOf, pickSet, syncDaySelect, winDays, shownDays, Y, SLICE, sliceKey, sliceTables, applySlice, inLane, columns,
    laneLayout, timeSpan, itemName, scopeText, badge, hasLabel, labelClass, eventStyle, cardsIn, hasBand, bandRuns, missingSeats,
    teamsText, roleMark, peopleTitle, cardBody,
  });
  window.RCJCalendarParts = C;
})();
