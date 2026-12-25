/* The small calendar (calendar/_mini.html, core.calendar.component.mini_context): the calendar
 * component in window mode around the page's own item.
 *
 * RCJMini.show(items, options) draws the items ({id, name, day, start, end, tables, level, reasons}; minutes)
 * as the proposed layer and moves the window to them: every day that holds an item, side by side
 * as day groups, MARGIN minutes before the first and after the last, the items' location columns
 * (on one day plus their nearest neighbours of the same group up to COLUMNS), and the Calendar
 * items lane for an item without a location. The server opens it with the same rule for one day
 * (mini_window): keep the two in step. `options` may name another {margin, tables, lane}
 * (plan_preview.js). Dragging an item there fires "rcj-proposed-change"
 * (calendar_grid.js) with the moved items; the page writes them back into its inputs.
 *
 * A form with one datetime and one location can bind itself instead: an element
 * [data-mini-bind] names its inputs (data-start: a datetime-local, data-location: a single pick list,
 * data-length: minutes, blank = data-default-length) and the item's data-name. The window follows
 * those inputs as they change; a drag writes them back and fires "input" on the form.
 */
(() => {
  'use strict';
  const root = document.getElementById('cal-app');
  if (!root || !root.dataset.window || !window.RCJCalendar) return;
  const cal = window.RCJCalendar;
  const MARGIN = 90, COLUMNS = 4, MIN_COLUMN = 64, GUTTER = 50;
  // As many columns as fit the box (never fewer than the item's own): no column is cut off.
  const fits = () => Math.max(1, Math.floor(((root.querySelector('[data-calendar-host]') || root).clientWidth - GUTTER) / MIN_COLUMN));
  const caption = root.querySelector('[data-mini-caption]');
  const hhmm = RCJLocalTime.hhmm;

  function windowFor(items, { margin = MARGIN, tables, lane }) {
    const days = [...new Set(items.map((i) => i.day))].sort();
    const all = cal.data().tables, order = all.map((t) => t.id);
    const group = Object.fromEntries(all.map((t) => [t.id, t.group]));
    const held = new Set(items.flatMap((i) => i.tables || []));
    const own = order.filter((id) => held.has(id));
    let cols = own;
    if (own.length && days.length === 1) { // one day: a few neighbours show what is next door
      const same = order.filter((id) => group[id] === group[own[0]]), at = same.indexOf(own[0]);
      const away = (id) => [Math.abs(same.indexOf(id) - at), same.indexOf(id) < at ? 1 : 0];
      const near = same.filter((id) => !held.has(id)).sort((a, b) => away(a)[0] - away(b)[0] || away(a)[1] - away(b)[1]);
      const keep = new Set(own.concat(near.slice(0, Math.max(0, Math.min(COLUMNS, fits()) - own.length))));
      cols = order.filter((id) => keep.has(id));
    }
    const s = Math.min(...items.map((i) => i.start)), e = Math.max(...items.map((i) => i.end));
    return {
      day: days[0],
      days,
      from: Math.max(0, Math.floor((s - margin) / 15) * 15),
      to: Math.min(1440, Math.ceil((e + margin) / 15) * 15),
      tables: tables ?? cols,
      lane: lane ?? (!own.length || items.some((i) => !(i.tables || []).length)),
    };
  }

  function show(items, options = {}) {
    cal.setProposed(items);
    if (!items.length) {
      if (caption) caption.textContent = 'Nothing placed yet: give it a day and a time.';
      return;
    }
    const w = windowFor(items, options);
    cal.setWindow(w);
    if (caption) {
      const names = w.days.map((day) => dayName(day, w.days.length > 1 ? 'short' : 'full'));
      caption.textContent = names.join(', ') + ' · ' + hhmm(w.from) + '–' + hhmm(w.to);
    }
  }
  function dayName(date, key) {
    const d = cal.data().days.find((x) => x.date === date);
    return d ? d[key] : date;
  }

  window.RCJMini = { show };

  /* ---- a form with one datetime and one location (the match page) ---- */
  const bind = document.querySelector('[data-mini-bind]');
  if (!bind) return;
  const pick = (sel) => (sel ? document.querySelector(sel) : null);
  const start = pick(bind.dataset.start), place = pick(bind.dataset.location), length = pick(bind.dataset.length);
  const fallback = +bind.dataset.defaultLength || 60;
  function read() {
    const v = start ? start.value : '';
    if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(v)) return [];
    const s = +v.slice(11, 13) * 60 + +v.slice(14, 16), n = (length && +length.value) || fallback;
    const table = place && place.querySelector('input:checked');
    return [{ id: -1, name: bind.dataset.name || '', day: v.slice(0, 10), start: s, end: Math.min(1440, s + n), tables: table && table.value ? [+table.value] : [] }];
  }
  const follow = () => show(read());
  for (const el of [start, place, length]) if (el) { el.addEventListener('input', follow); el.addEventListener('change', follow); }
  addEventListener('rcj-proposed-change', (e) => {
    const p = e.detail.items[0];
    if (!p || !start) return;
    start.value = p.day + 'T' + hhmm(p.start);
    const box = place && (p.tables || []).length && place.querySelector('input[value="' + p.tables[0] + '"]');
    if (box) { box.checked = true; if (place.picklist) place.picklist.refresh(); }
    if (length && p.end - p.start !== ((+length.value) || fallback)) length.value = String(p.end - p.start);
    start.dispatchEvent(new Event('input', { bubbles: true }));
  });
  follow();
})();
