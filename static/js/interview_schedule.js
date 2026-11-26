/* The Schedule tab's preview (templates/interviews/schedule.html): the planned interviews as the
 * proposed layer of the small calendar (calendar/_mini.html, calendar_app.js in window mode), every
 * planned day side by side, next to the rooms and the fields of their sports. A drag there fires
 * "rcj-proposed-change": the moved time and room go into the slots Schedule posts (the form's
 * "items" input), and the page asks the server for the calendar's checks again (POST probe=1,
 * interviews.schedule_views.ScheduleView), shown on the items and in the table.
 */
(() => {
  'use strict';
  const cal = window.RCJCalendar, data = document.getElementById('plan-data');
  if (!cal || !data) return;
  const { items: slots, sports } = JSON.parse(data.textContent);
  if (!slots.length) return;
  const form = document.querySelector('[data-interview-plan]');
  const input = form && form.querySelector('input[name="items"]');
  const status = document.querySelector('[data-plan-status]');
  const caption = document.querySelector('[data-mini-caption]');
  const MARGIN = 60;
  const pad = (n) => String(n).padStart(2, '0');
  const hhmm = (m) => pad(Math.floor(m / 60)) + ':' + pad(m % 60);
  const minutes = (stamp) => +stamp.slice(11, 13) * 60 + +stamp.slice(14, 16);
  const say = (text) => { if (status) status.textContent = text; };
  const proposed = () => slots.map((s, n) => ({
    id: -(n + 1), name: s.label, day: s.start.slice(0, 10), start: minutes(s.start), end: minutes(s.end),
    tables: [s.room], level: s.level, reasons: s.reasons,
  }));

  // The window: every planned day, an hour around the planned times, the planned rooms plus every
  // room, other location and field of the interviews' sports (empty columns draw narrow), and the
  // Calendar items lane when an item of those days holds no location. On a narrow screen the
  // grid scrolls sideways to the first planned interview.
  function frame() {
    const items = proposed();
    const days = [...new Set(items.map((i) => i.day))].sort();
    const from = Math.max(0, Math.floor((Math.min(...items.map((i) => i.start)) - MARGIN) / 15) * 15);
    const to = Math.min(1440, Math.ceil((Math.max(...items.map((i) => i.end)) + MARGIN) / 15) * 15);
    const held = new Set(items.map((i) => i.tables[0]));
    const tables = cal.data().tables
      .filter((t) => held.has(t.id) || t.group === 'room' || t.group === 'other' || sports.includes(t.group))
      .map((t) => t.id);
    // calendar_app.js puts an item in the lane when it holds no card column (cardsIn).
    const lane = cal.data().events.some((e) => (e.venue || !(e.held || []).length) && e.segments.some((s) => days.includes(s.day)));
    cal.setProposed(items);
    cal.setWindow({ day: days[0], days, from, to, tables, lane });
    if (caption) {
      const name = (date) => { const d = cal.data().days.find((x) => x.date === date); return d ? d[days.length > 1 ? 'short' : 'full'] : date; };
      caption.textContent = days.map(name).join(', ') + ' · ' + hhmm(from) + '–' + hhmm(to);
    }
    const host = document.querySelector('#cal-app [data-calendar-host]'), first = host && host.querySelector('.cal2-prop');
    if (first) host.scrollLeft += first.getBoundingClientRect().left - host.getBoundingClientRect().left - 60;
  }

  function fill() {
    slots.forEach((s, n) => {
      const row = document.querySelector('tr[data-slot="' + n + '"]');
      if (!row) return;
      row.querySelector('[data-slot-when]').textContent = s.when;
      row.querySelector('[data-slot-where]').textContent = s.where;
      const cell = row.querySelector('[data-slot-checks]');
      cell.replaceChildren(...(s.reasons.length
        ? s.reasons.map((r) => Object.assign(document.createElement('div'), { className: 'doc-hint', textContent: r }))
        : [Object.assign(document.createElement('span'), { className: 'muted', textContent: 'No warnings' })]));
    });
  }

  let seq = 0;
  const unchecked = new Set(); // slots moved since the last check that came back
  async function check() {
    if (input) input.value = JSON.stringify(slots);
    if (!form) return;
    const mine = ++seq;
    say('Checking…');
    const body = new FormData(form);
    body.set('probe', '1');
    let r = null, j = {};
    try {
      r = await fetch(form.action, { method: 'POST', body, credentials: 'same-origin', headers: { Accept: 'application/json' } });
      j = await r.json();
    } catch (e) { /* offline, or an answer that is not JSON: said below */ }
    if (mine !== seq) return; // a newer drag is being checked
    if (!r || !r.ok || !Array.isArray(j.items)) {
      // Schedule saves past warnings, so a moved slot must not keep its old "no warnings".
      const reason = 'Not checked at its new time. Move it again or Preview again.';
      unchecked.forEach((n) => Object.assign(slots[n], { level: 'amber', reasons: [reason] }));
      cal.setProposed(proposed());
      if (input) input.value = JSON.stringify(slots);
      fill();
      say((j && j.error) || 'The checks could not be run. Move the interview again or Preview again.');
      return;
    }
    unchecked.clear();
    j.items.forEach((it, n) => Object.assign(slots[n], { level: it.level, reasons: it.reasons, when: it.when, where: it.where }));
    cal.setProposed(proposed());
    if (input) input.value = JSON.stringify(slots);
    fill();
    const warned = slots.filter((s) => s.reasons.length).length;
    say(warned ? warned + ' interview' + (warned === 1 ? ' has' : 's have') + ' warnings.' : 'Checked: no warnings.');
  }

  addEventListener('rcj-proposed-change', (e) => {
    for (const p of e.detail.items) {
      const s = slots[-p.id - 1];
      if (!s) continue;
      unchecked.add(-p.id - 1);
      s.start = p.day + 'T' + hhmm(p.start);
      s.end = p.day + 'T' + hhmm(Math.min(p.end, 1439)); // an item ends on its own day ("24:00" is no time)
      if ((p.tables || []).length) s.room = p.tables[0];
    }
    check();
  });
  frame();
})();
