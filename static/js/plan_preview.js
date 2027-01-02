/* A planner's preview on the small calendar (calendar/_mini.html, calendar_core.js in window mode):
 * the interview Schedule tab (templates/interviews/schedule.html) and the Rescue stage's Runs page
 * (templates/rescue/run_overview.html). The planned slots are the proposed layer, every planned day
 * side by side, next to the location groups the page names. A drag there fires
 * "rcj-proposed-change": the moved time and location go into the slots the page posts (the
 * [data-plan-form] form's "items" input), and the page asks the server for its checks again (POST
 * probe=1), shown on the items and in the table (tr[data-slot]). A control in a row with
 * data-slot-field="<key>" (a judge pick) sets that key of its slot and checks again too.
 *
 * #plan-data: {items: [{start, end, table, label, level, reasons, when, where, ...}], groups: [...]}.
 */
(() => {
  'use strict';
  const cal = window.RCJCalendar, data = document.getElementById('plan-data');
  if (!cal || !data) return;
  const { items: slots, groups } = JSON.parse(data.textContent);
  if (!slots.length) return;
  const form = document.querySelector('[data-plan-form]');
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
    tables: [s.table], level: s.level, reasons: s.reasons,
  }));

  // The window: every planned day, an hour around the planned times, the planned locations plus
  // every location of the page's groups (empty columns draw narrow), and the Calendar items lane
  // when an item of those days holds no location. On a narrow screen the grid scrolls sideways to
  // the first planned slot.
  function frame() {
    const items = proposed();
    const days = [...new Set(items.map((i) => i.day))].sort();
    const from = Math.max(0, Math.floor((Math.min(...items.map((i) => i.start)) - MARGIN) / 15) * 15);
    const to = Math.min(1440, Math.ceil((Math.max(...items.map((i) => i.end)) + MARGIN) / 15) * 15);
    const held = new Set(items.map((i) => i.tables[0]));
    const tables = cal.data().tables.filter((t) => held.has(t.id) || groups.includes(t.group)).map((t) => t.id);
    // calendar_core.js puts an item in the lane when it holds no card column (cardsIn).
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
        : [Object.assign(document.createElement('span'), { className: 'muted', textContent: gettext('No warnings') })]));
    });
  }

  const unchecked = new Set(); // slots changed since the last check that came back
  let checking = false, changed = false;
  async function ask() {
    const body = new FormData(form);
    body.set('probe', '1');
    let r = null, j = {};
    try {
      // getAttribute: an <input name="action"> in the form shadows form.action.
      r = await fetch(form.getAttribute('action') || location.href, { method: 'POST', body, credentials: 'same-origin', headers: { Accept: 'application/json' }, signal: AbortSignal.timeout(20000) });
      j = await r.json();
    } catch (e) { /* offline, no answer in time, or one that is not JSON: said by check */ }
    return [r, j];
  }

  // One check runs at a time. Changes made meanwhile are checked together once it has answered,
  // and that answer, about slots that have moved since, is dropped.
  async function check() {
    if (input) input.value = JSON.stringify(slots);
    if (!form) return;
    say(gettext('Checking…'));
    changed = true;
    if (checking) return;
    checking = true;
    let r, j;
    while (changed) {
      changed = false;
      [r, j] = await ask();
    }
    checking = false;
    if (!r || !r.ok || !Array.isArray(j.items)) {
      // Saving goes past warnings, so a changed slot must not keep its old "no warnings".
      const reason = gettext('Not checked after the change. Change it again or preview again.');
      unchecked.forEach((n) => Object.assign(slots[n], { level: 'amber', reasons: [reason] }));
      cal.setProposed(proposed());
      if (input) input.value = JSON.stringify(slots);
      fill();
      say((j && j.error) || gettext('The checks could not be run. Change it again or preview again.'));
      return;
    }
    unchecked.clear();
    // The answer's end is the length the saved run will have (its round's), whatever a resize drew.
    j.items.forEach((it, n) => Object.assign(slots[n], { level: it.level, reasons: it.reasons, when: it.when, where: it.where, end: it.end || slots[n].end }));
    cal.setProposed(proposed());
    if (input) input.value = JSON.stringify(slots);
    fill();
    const warned = slots.filter((s) => s.reasons.length).length;
    say(warned
      ? interpolate(gettext('Checked: %(warned)s of %(total)s with warnings.'), { warned, total: slots.length }, true)
      : gettext('Checked: no warnings.'));
  }

  addEventListener('rcj-proposed-change', (e) => {
    for (const p of e.detail.items) {
      const s = slots[-p.id - 1];
      if (!s) continue;
      unchecked.add(-p.id - 1);
      s.start = p.day + 'T' + hhmm(p.start);
      s.end = p.day + 'T' + hhmm(Math.min(p.end, 1439)); // an item ends on its own day ("24:00" is no time)
      if ((p.tables || []).length) s.table = p.tables[0];
    }
    check();
  });
  document.addEventListener('change', (e) => {
    const control = e.target.closest('[data-slot-field]'), row = control && control.closest('tr[data-slot]');
    // Only the picked radio: the pick list's own search box fires change too (5+ judges).
    if (!row || !slots[+row.dataset.slot] || !e.target.matches('input[type=radio]')) return;
    slots[+row.dataset.slot][control.dataset.slotField] = e.target.value;
    unchecked.add(+row.dataset.slot);
    check();
  });
  frame();
})();
