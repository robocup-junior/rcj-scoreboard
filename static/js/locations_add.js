/* The Add fields page (templates/locations/add.html, core.views.locations.FieldsAddView).
 *
 * The Type pick list and the leagues pick list follow the group; a soccer type ticks the leagues set
 * to it until the user ticks leagues themselves. The names are numbered on from the
 * highest number in use, as the server does, and drawn as dashed columns ("Line 3 (new)") on the
 * venue calendar below, after the existing ones of their group (RCJCalendar.setProposedColumns).
 */
(() => {
  'use strict';
  const form = document.querySelector('[data-loc-add-form]');
  if (!form) return;
  const DATA = rcj.data('loc-add-data');
  const $ = (s) => form.querySelector(s);
  const el = {
    group: $('[data-loc-group]'), typeRow: $('[data-loc-type-row]'), more: $('[data-loc-more]'),
    prefix: $('[data-loc-prefix]'), count: $('[data-loc-count]'), preview: $('[data-loc-preview]'), day: $('[data-loc-day]'),
  };
  const lists = window.RCJLocLeagues.wire(form, DATA);
  const cal = () => window.RCJCalendar;
  const v = DATA.values || {};
  let prefixTouched = !!v.prefix;
  let leaguesTouched = !!(v.leagues && v.leagues.length);
  let ticking = false; // our own pick-list changes are not the user's
  const groupValue = () => rcj.picked(el.group);
  const typeText = () => {
    const box = lists.type() && el.typeRow.querySelector('[data-loc-type]:not([hidden]) input:checked');
    return box ? box.closest('[data-pl-row]').textContent.trim() : '';
  };
  const pickedLeagues = () => [...form.querySelectorAll('[data-loc-leagues]:not([hidden]) input[name="leagues"]:checked')].map((b) => +b.value);

  function setGroup(type, leagues) {
    ticking = true;
    lists.setGroup(groupValue(), { type, leagues });
    el.more.hidden = el.typeRow.hidden; // Test field and Feature field are for typed fields
    ticking = false;
  }
  // A soccer type ticks its leagues until the user ticked some.
  function tickTypeLeagues() {
    if (groupValue() !== 'soccer' || leaguesTouched) return;
    ticking = true;
    lists.tickTypeLeagues();
    ticking = false;
  }

  function defaultPrefix() {
    const g = DATA.groups.find((x) => x.group === groupValue());
    if (groupValue() === 'rescue' && typeText()) return typeText();
    return g ? g.prefix : 'Field';
  }

  /* The new names, numbered on from the highest number in use; from a calendar item (exact) the
     one name as typed. */
  function names() {
    const prefix = el.prefix.value.trim().replace(/\s+/g, ' ');
    if (DATA.exact) return prefix ? [prefix] : null;
    const n = parseInt(el.count.value, 10);
    if (!prefix || !(n >= 1 && n <= DATA.maxBulk)) return null;
    const re = new RegExp('^' + prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ' (\\d+)$', 'i');
    const used = DATA.usedNames.map((x) => re.exec(x.trim())).filter(Boolean).map((m) => +m[1]);
    const start = (used.length ? Math.max(...used) : 0) + 1;
    return Array.from({ length: n }, (_, i) => prefix + ' ' + (start + i));
  }

  function preview() {
    const list = names();
    const group = groupValue();
    if (!list) {
      el.preview.textContent = DATA.exact ? 'Enter a name.' : 'Enter a name start and how many (1 to ' + DATA.maxBulk + ').';
      if (cal()) cal().setProposedColumns(group, []);
      return;
    }
    const shown = list.length > 6 ? list.slice(0, 5).concat(['…', list[list.length - 1]]) : list;
    el.preview.textContent = 'Creates ' + shown.join(', ') + '.';
    if (!cal()) return;
    const typeLine = typeText();
    const test = !el.typeRow.hidden && form.querySelector('[data-loc-test]').checked;
    const leagues = pickedLeagues();
    cal().setProposedColumns(group, list.map((name, i) => ({
      id: 'new-' + i, name: name + ' (new)', short: name, group, groupLabel: DATA.groupLabels[group] || '',
      typeLine: [typeLine, test ? 'test' : ''].filter(Boolean).join(' · '), badge: '', test, leagues,
      windows: {}, paintable: false, digest: '', proposed: true,
    })));
    requestAnimationFrame(showNew);
  }

  /* Scroll the preview so the new columns are in view: as many existing ones of the group beside
     them as fit, but the first new column never hides under the time gutter. */
  function showNew() {
    const host = document.querySelector('[data-calendar-host]');
    const heads = host ? [...host.querySelectorAll('.cal2-lhnew')] : [];
    if (!heads.length) return;
    const box = host.getBoundingClientRect();
    const x = (node, side) => node.getBoundingClientRect()[side] - box.left + host.scrollLeft;
    const gutter = (host.querySelector('.cal2-gut') || { offsetWidth: 0 }).offsetWidth;
    const first = x(heads[0], 'left') - gutter, last = x(heads[heads.length - 1], 'right');
    host.scrollLeft = Math.max(0, Math.min(first, last - host.clientWidth));
  }

  /* --- wiring --- */
  el.group.addEventListener('change', (e) => {
    if (e.target.type !== 'radio') return; // not the pick list's search box
    leaguesTouched = false;
    setGroup(null, []);
    tickTypeLeagues();
    if (!prefixTouched) el.prefix.value = defaultPrefix();
    preview();
  });
  el.typeRow.addEventListener('change', (e) => {
    if (e.target.type !== 'radio') return;
    tickTypeLeagues();
    if (!prefixTouched) el.prefix.value = defaultPrefix();
    preview();
  });
  form.querySelector('[data-loc-test]').addEventListener('change', preview);
  for (const fs of form.querySelectorAll('[data-loc-leagues]')) {
    const touched = () => { if (!ticking) { leaguesTouched = true; preview(); } };
    fs.addEventListener('picklist:change', touched);
    fs.addEventListener('change', (e) => { if (e.target.name === 'leagues') touched(); });
  }
  el.prefix.addEventListener('input', () => { prefixTouched = true; preview(); });
  el.count.addEventListener('input', preview);
  form.addEventListener('submit', () => { el.day.value = new URLSearchParams(location.search).get('day') || el.day.value; });
  const cancel = document.querySelector('[data-loc-cancel]');
  if (cancel) cancel.addEventListener('click', () => { // back on the day shown here now
    const day = new URLSearchParams(location.search).get('day');
    if (!day) return;
    const url = new URL(cancel.href);
    url.searchParams.set('day', day);
    cancel.href = url.toString();
  });
  // From a calendar item: the tab that item's page opened closes; one opened some other way
  // (no opener) cannot, so it goes back to that page.
  const closeTab = document.querySelector('[data-loc-close-tab]');
  if (closeTab) closeTab.addEventListener('click', () => {
    if (window.opener && !window.opener.closed) { window.close(); return; }
    location.href = closeTab.dataset.back;
  });

  /* --- the first state (a refused add: what was typed). After every deferred script ran, so the
     pick lists and the calendar are set up. --- */
  function first() {
    setGroup(v.table_type, v.leagues);
    tickTypeLeagues();
    if (!el.prefix.value) el.prefix.value = defaultPrefix();
    preview();
  }
  if (document.readyState === 'loading' || document.readyState === 'interactive') addEventListener('DOMContentLoaded', first);
  else first();
})();
