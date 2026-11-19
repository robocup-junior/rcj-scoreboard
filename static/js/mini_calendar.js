/* The small calendar (calendar/_mini.html, core.calendar_component.mini_context): the calendar
 * component in window mode around the page's own item.
 *
 * RCJMini.show(items) draws the items ({id, name, day, start, end, tables, level, reasons}; minutes)
 * as the proposed layer and moves the window to them: one day (the first item's, or the day the
 * user picked while it still holds an item), MARGIN minutes before and after that day's items, their
 * location columns plus their nearest neighbours of the same group up to COLUMNS, or the Calendar
 * items lane for an item without a location. Items on several days get one button per day with
 * its count above the grid ([data-mini-days]); a button shows that day. The server opens it with
 * the same rule (mini_window): keep the two in step. Dragging an item there fires
 * "rcj-proposed-change" (calendar_app.js) with the moved items; the page writes them back into
 * its inputs.
 *
 * A form with one datetime and one location can bind itself instead: an element
 * [data-mini-bind] names its inputs (data-start: a datetime-local, data-location: a select,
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
  const caption = root.querySelector('[data-mini-caption]'), dayBar = root.querySelector('[data-mini-days]');
  const pad = (n) => String(n).padStart(2, '0');
  const hhmm = (m) => pad(Math.floor(m / 60)) + ':' + pad(m % 60);

  function windowFor(items, day = items[0].day) {
    const today = items.filter((i) => i.day === day);
    const tables = cal.data().tables, order = tables.map((t) => t.id);
    const group = Object.fromEntries(tables.map((t) => [t.id, t.group]));
    const held = new Set(today.flatMap((i) => i.tables || []));
    const own = order.filter((id) => held.has(id));
    let cols = own;
    if (own.length) {
      const same = order.filter((id) => group[id] === group[own[0]]), at = same.indexOf(own[0]);
      const away = (id) => [Math.abs(same.indexOf(id) - at), same.indexOf(id) < at ? 1 : 0];
      const near = same.filter((id) => !held.has(id)).sort((a, b) => away(a)[0] - away(b)[0] || away(a)[1] - away(b)[1]);
      const keep = new Set(own.concat(near.slice(0, Math.max(0, Math.min(COLUMNS, fits()) - own.length))));
      cols = order.filter((id) => keep.has(id));
    }
    const s = Math.min(...today.map((i) => i.start)), e = Math.max(...today.map((i) => i.end));
    return {
      day,
      from: Math.max(0, Math.floor((s - MARGIN) / 15) * 15),
      to: Math.min(1440, Math.ceil((e + MARGIN) / 15) * 15),
      tables: cols,
      lane: !own.length || today.some((i) => !(i.tables || []).length),
    };
  }

  let last = [], picked = '';
  function show(items) {
    last = items;
    cal.setProposed(items);
    const days = [...new Set(items.map((i) => i.day))].sort(), day = days.includes(picked) ? picked : days[0];
    drawDays(days, day);
    if (!items.length) {
      if (caption) caption.textContent = 'Nothing placed yet: give it a day and a time.';
      return;
    }
    const w = windowFor(items, day);
    cal.setWindow(w);
    if (caption) caption.textContent = dayName(w.day, 'full') + ' · ' + hhmm(w.from) + '–' + hhmm(w.to);
  }
  function dayName(date, key) {
    const d = cal.data().days.find((x) => x.date === date);
    return d ? d[key] : date;
  }
  // The buttons are drawn again on every change; the one that had focus gets it back.
  function drawDays(days, shown) {
    if (!dayBar) return;
    const focused = dayBar.contains(document.activeElement) ? document.activeElement.dataset.miniDay : null;
    dayBar.hidden = days.length < 2;
    dayBar.replaceChildren(...(days.length < 2 ? [] : days.map((day) => {
      const n = last.filter((i) => i.day === day).length, b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-sm ' + (day === shown ? 'btn-primary' : 'btn-outline-secondary');
      b.setAttribute('aria-pressed', day === shown ? 'true' : 'false');
      b.dataset.miniDay = day;
      b.textContent = dayName(day, 'short') + ' · ' + n;
      b.addEventListener('click', () => { picked = day; show(last); });
      return b;
    })));
    const again = focused && dayBar.querySelector('[data-mini-day="' + focused + '"]');
    if (again) again.focus();
  }

  window.RCJMini = { show, windowFor };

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
    return [{ id: -1, name: bind.dataset.name || '', day: v.slice(0, 10), start: s, end: Math.min(1440, s + n), tables: place && place.value ? [+place.value] : [] }];
  }
  const follow = () => show(read());
  for (const el of [start, place, length]) if (el) { el.addEventListener('input', follow); el.addEventListener('change', follow); }
  addEventListener('rcj-proposed-change', (e) => {
    const p = e.detail.items[0];
    if (!p || !start) return;
    start.value = p.day + 'T' + hhmm(p.start);
    if (place && (p.tables || []).length && place.querySelector('option[value="' + p.tables[0] + '"]')) place.value = String(p.tables[0]);
    if (length && p.end - p.start !== ((+length.value) || fallback)) length.value = String(p.end - p.start);
    start.dispatchEvent(new Event('input', { bubbles: true }));
  });
  follow();
})();
