/* The stage fixtures page: team drag and drop (swap, leave out, bring in), the fixture cards'
 * link to the embedded calendar (static/js/calendar_app.js, window.RCJCalendar), Continue, the
 * Withdraw pop-up, and the stage's clash notices above the page, filled again after each calendar
 * write.
 *
 * Pairings are never written from here. A drag changes the *edits* (seat swaps, benched and
 * brought-in teams) and reloads the page with them as parameters, so the server shows the
 * proposal it would generate (soccer.fixtures.edits). Generate posts the same edits. The
 * calendar's writes go through its own endpoints.
 */
(() => {
  'use strict';
  const app = document.getElementById('fx-app');
  if (!app) return;
  const $ = (s, r = app) => r.querySelector(s);
  const $$ = (s, r = app) => [...r.querySelectorAll(s)];
  const STAGE = +app.dataset.stage;
  const EDITABLE = !!app.dataset.editable;
  const E = JSON.parse(document.getElementById('fx-edits').textContent || '{}');
  const cal = () => window.RCJCalendar;
  let drag = null; // {team, fromSeat} while a team is dragged

  /* ---- edits: swap, leave out, bring in ---- */
  const copy = () => ({ bench: new Set(E.bench || []), bring: new Set(E.bring || []), seats: Object.assign({}, E.seats || {}) });
  function leave(e, team) { // a team stops playing: a brought-in one is dropped again, a roster one is benched
    if (e.bring.has(team)) e.bring.delete(team); else e.bench.add(team);
    for (const k of Object.keys(e.seats)) if (e.seats[k] === team) delete e.seats[k];
  }
  function join(e, team) {
    if (e.bench.has(team)) e.bench.delete(team); else e.bring.add(team);
  }
  function go(e) {
    const p = new URLSearchParams();
    [...e.bench].forEach((t) => p.append('bench', t));
    [...e.bring].forEach((t) => p.append('bring', t));
    for (const k of Object.keys(e.seats)) p.set('seat-' + k, e.seats[k]);
    const q = p.toString();
    location.assign(app.dataset.pageUrl + (q ? '?' + q : '') + '#fx-fixtures');
  }
  const seatOf = (team) => { const s = $$('.fx2-slot.is-seat').find((x) => +x.dataset.team === team); return s ? s.dataset.seat : null; };

  function dropOnSlot(slot) {
    const d = drag; drag = null;
    if (!d) return;
    const k2 = slot.dataset.seat, u = +slot.dataset.team, t = d.team;
    if (t === u) return;
    const e = copy();
    const k1 = d.fromSeat || seatOf(t);
    if (k1) { e.seats[k1] = u; e.seats[k2] = t; } else { // t was out: it takes u's place and u goes out
      leave(e, u); join(e, t); e.seats[k2] = t;
    }
    go(e);
  }

  function wireTeams() {
    if (!EDITABLE) return;
    const list = $('#fx-team-list');
    if (list) {
      list.addEventListener('change', (ev) => {
        const row = ev.target.closest('.fx2-team');
        if (!row || !ev.target.matches('input[type=checkbox]')) return;
        const e = copy(), t = +row.dataset.team;
        ev.target.checked ? join(e, t) : leave(e, t);
        go(e);
      });
      list.addEventListener('dragstart', (ev) => {
        const row = ev.target.closest('.fx2-team');
        if (!row) return;
        drag = { team: +row.dataset.team, fromSeat: null };
        ev.dataTransfer.setData('text/plain', 'team:' + row.dataset.team);
        ev.dataTransfer.effectAllowed = 'move';
      });
      list.addEventListener('dragend', () => { drag = null; });
    }
    const box = $('#fx-teams');
    box.addEventListener('dragover', (ev) => { if (drag && drag.fromSeat) { ev.preventDefault(); box.classList.add('over'); } });
    box.addEventListener('dragleave', () => box.classList.remove('over'));
    box.addEventListener('drop', (ev) => { // a seated team dropped on the list is left out
      box.classList.remove('over');
      if (!drag || !drag.fromSeat) return;
      ev.preventDefault();
      const t = drag.team; drag = null;
      const e = copy(); leave(e, t); go(e);
    });
    for (const chip of $$('.fx2-chip[draggable="true"]')) {
      chip.addEventListener('dragstart', (ev) => {
        const slot = chip.closest('.fx2-slot');
        drag = { team: +chip.dataset.team, fromSeat: slot ? slot.dataset.seat : null };
        ev.dataTransfer.setData('text/plain', 'team:' + chip.dataset.team);
        ev.dataTransfer.effectAllowed = 'move';
      });
      chip.addEventListener('dragend', () => { drag = null; });
    }
    for (const slot of $$('.fx2-slot.is-seat')) {
      slot.addEventListener('dragover', (ev) => { if (drag) { ev.preventDefault(); slot.classList.add('over'); } });
      slot.addEventListener('dragleave', () => slot.classList.remove('over'));
      slot.addEventListener('drop', (ev) => { ev.preventDefault(); ev.stopPropagation(); slot.classList.remove('over'); dropOnSlot(slot); });
    }
  }

  /* ---- fixture cards and the embedded calendar ---- */
  const cardKey = (el) => el.closest('[data-key]').dataset.key;
  const hhmm = (m) => String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  function whereText(D, m) {
    const day = D.days.find((d) => d.date === m.day);
    const table = D.tables.find((t) => t.id === m.table);
    return (day ? day.short.split(' ')[0] : '') + ' ' + hhmm(m.start) + (day ? ' ' + day.zone : '') + (table ? ' ' + (table.short || table.name) : '');
  }
  function syncCards() {
    const c = cal();
    if (!c) return;
    const D = c.data();
    for (const card of $$('[data-match]')) {
      const key = card.dataset.key, m = c.match(key);
      if (!m) continue;
      const placed = m.day != null;
      card.classList.toggle('is-unplaced', !placed);
      const where = $('[data-where]', card);
      if (where) where.textContent = placed ? whereText(D, m) : pgettext('match', 'unplaced');
      const box = $('[data-card-select]', card);
      if (box) box.checked = c.isSelected(key);
      card.classList.toggle('is-sel', c.isSelected(key));
    }
    // A played match without a time is not one still to schedule (``Match.is_unscheduled``).
    const own = D.matches.filter((m) => m.stage === STAGE).length, free = D.unplaced.filter((m) => m.stage === STAGE && !m.done).length;
    const step = $('.fx2-step:nth-child(3)'), any = own || D.unplaced.some((m) => m.stage === STAGE);
    if (step && any) {
      $('.fx2-st', step).textContent = own + free
        ? interpolate(gettext('%(placed)s of %(total)s scheduled'), { placed: own, total: own + free }, true)
        : gettext('Nothing to schedule');
      step.classList.toggle('is-done', !free); step.classList.toggle('is-warn', !!free);
    }
  }
  function wireCards() {
    const box = $('[data-fixtures-box]');
    for (const grip of $$('[data-grip]')) {
      grip.addEventListener('dragstart', (ev) => { const c = cal(); if (c) c.dragMatch(ev, cardKey(grip), grip.closest('.fx2-card')); });
      grip.addEventListener('dragend', () => { const c = cal(); if (c) c.endDrag(); });
    }
    app.addEventListener('change', (ev) => {
      if (!ev.target.matches('[data-card-select]')) return;
      const c = cal();
      if (c) c.setSelected(cardKey(ev.target), ev.target.checked);
    });
    /* dropping a placed match back on the fixtures box returns it to unplaced */
    const placedDrag = () => { const c = cal(); const m = c && c.dragging(); return m && m.day != null ? m : null; };
    box.addEventListener('dragover', (ev) => { if (placedDrag()) { ev.preventDefault(); box.classList.add('over'); } });
    box.addEventListener('dragleave', (ev) => { if (!box.contains(ev.relatedTarget)) box.classList.remove('over'); });
    box.addEventListener('drop', (ev) => {
      box.classList.remove('over');
      const m = placedDrag();
      if (!m) return;
      ev.preventDefault();
      cal().endDrag();
      cal().unplace(m);
    });
    const calEl = document.getElementById('cal-app');
    if (calEl) {
      calEl.addEventListener('rcj-calendar-reload', () => { syncCards(); refreshNote(); });
      calEl.addEventListener('rcj-calendar-selection', syncCards);
    }
    syncCards();
  }

  /* ---- Continue: everything that can be checked, then "Continue anyway" or "Stay here" ---- */
  const btn = $('#fx-continue-btn'), dlg = $('#fx-continue-dialog');
  const notices = $('[data-clash-host]'); // {% clash_notices stage %}: only for who may schedule
  async function fetchChecks(withNotices = false) {
    const url = new URL(app.dataset.checksUrl, location.href);
    if (withNotices) url.searchParams.set('notices', '1');
    const r = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!r.ok) throw new Error('checks ' + r.status);
    return r.json();
  }
  let refreshes = 0; // after quick writes, only the newest answer is shown
  async function refreshNote() {
    const mine = ++refreshes;
    try {
      const j = await fetchChecks(!!notices);
      if (mine !== refreshes) return;
      $('[data-continue-note]').textContent = j.checks.length
        ? interpolate(ngettext('%(n)s thing to check before you continue', '%(n)s things to check before you continue', j.checks.length), { n: j.checks.length }, true)
        : '';
      const step = $('.fx2-step:nth-child(4)');
      if (step) { step.classList.toggle('is-done', !j.checks.length); step.classList.toggle('is-warn', !!j.checks.length); }
      if (notices && typeof j.notices_html === 'string') notices.innerHTML = j.notices_html;
    } catch (e) { /* the click asks again */ }
  }
  btn.addEventListener('click', async (ev) => {
    ev.preventDefault();
    let j;
    try { j = await fetchChecks(); } catch (e) { location.href = btn.href; return; }
    if (!j.checks.length) { location.href = j.next.url; return; }
    $('[data-continue-list]').replaceChildren(...j.checks.map((t) => { const li = document.createElement('li'); li.textContent = t; return li; }));
    $('[data-continue-go]').href = j.next.url;
    $('[data-continue-go]').textContent = gettext('Continue anyway');
    dlg.showModal();
  });
  $('[data-continue-stay]').addEventListener('click', () => dlg.close());

  /* ---- Withdraw: the stage's withdrawal confirmation (tournament:entry_withdraw) as a pop-up.
   * The link's GET answers with the question (JSON); Withdraw posts to the same URL, which
   * withdraws the team and comes back to this page. Without JavaScript, or when the question
   * cannot be fetched, the link opens the confirmation page. Covers the Teams box and the
   * Groups and seeds table below the app. ---- */
  document.addEventListener('click', async (ev) => {
    const link = ev.target.closest && ev.target.closest('a[data-withdraw-popup]');
    if (!link || !window.rcj || !window.rcj.dialog) return;
    if (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return; // a new tab gets the page
    ev.preventDefault();
    const answer = await window.rcj.api.get(link.href);
    const q = answer.ok && answer.body.action ? answer.body : null;
    if (!q) { location.assign(link.href); return; }
    const yes = await window.rcj.dialog.confirm({ title: q.title, body: q.body, lines: q.lines, action: q.action, tone: 'amber', anchor: link });
    if (!yes) return;
    const form = document.createElement('form');
    form.method = 'post';
    form.action = link.href;
    const token = document.createElement('input');
    token.type = 'hidden';
    token.name = 'csrfmiddlewaretoken';
    token.value = window.rcj.csrf();
    form.append(token);
    document.body.append(form);
    form.submit();
  });

  wireTeams();
  wireCards();
})();
