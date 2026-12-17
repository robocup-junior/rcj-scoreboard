/* The Add fields page (templates/locations/add.html, core.views.locations.FieldsAddView).
 *
 * The Type pick list and the leagues pick list follow the group; a soccer type ticks the leagues set
 * to it until the user ticks leagues themselves (LF-05). The names are numbered on from the
 * highest number in use, as the server does, and drawn as dashed columns ("Line 3 (new)") on the
 * venue calendar below, after the existing ones of their group (RCJCalendar.setProposedColumns).
 */
(() => {
  'use strict';
  const form = document.querySelector('[data-loc-add-form]');
  if (!form) return;
  const DATA = JSON.parse(document.getElementById('loc-add-data').textContent);
  const $ = (s) => form.querySelector(s);
  const el = {
    group: $('[data-loc-group]'), typeRow: $('[data-loc-type-row]'),
    prefix: $('[data-loc-prefix]'), count: $('[data-loc-count]'), preview: $('[data-loc-preview]'), day: $('[data-loc-day]'),
  };
  const TYPED = ['soccer', 'rescue'];
  const cal = () => window.RCJCalendar;
  const v = DATA.values || {};
  let prefixTouched = !!v.prefix;
  let leaguesTouched = !!(v.leagues && v.leagues.length);
  let ticking = false; // our own pick-list changes are not the user's
  // Group and Type are pick lists (radio rows). Type has one list per group ([data-loc-type]);
  // only the group's own list is enabled, so only its pick is sent.
  const checkedIn = (scope) => scope.querySelector('input[type="radio"]:checked:not(:disabled)');
  const groupValue = () => (checkedIn(el.group) || {}).value || '';
  const typeValue = () => (checkedIn(el.typeRow) || {}).value || '';
  const typeText = () => { const b = checkedIn(el.typeRow); return b ? b.closest('[data-pl-row]').textContent.trim() : ''; };

  const fieldset = (group) => form.querySelector('[data-loc-leagues="' + group + '"]');
  const pickedLeagues = () => {
    const fs = fieldset(groupValue());
    return fs ? [...fs.querySelectorAll('input[name="leagues"]:checked')].map((b) => +b.value) : [];
  };

  function setLeagues(fs, ticked) {
    ticking = true;
    for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) box.checked = ticked.includes(box.value);
    const list = fs.querySelector('[data-picklist]');
    if (list && list.picklist) list.picklist.set(ticked);
    window.RCJLocLeagues.sync(fs.querySelector('[data-loc-leagues-drop]'));
    ticking = false;
  }

  function setGroup(group, type, leagues) {
    const typed = TYPED.includes(group);
    el.typeRow.hidden = !typed;
    for (const box of form.querySelectorAll('[data-loc-type]')) {
      const mine = box.dataset.locType === group;
      const radios = [...box.querySelectorAll('input[type="radio"]')];
      box.hidden = !mine;
      for (const r of radios) r.disabled = !mine;
      if (!mine || !radios.length) continue;
      const want = type && radios.some((r) => r.value === type) ? type : radios[0].value;
      for (const r of radios) r.checked = r.value === want;
      const list = box.querySelector('[data-picklist]');
      if (list && list.picklist) list.picklist.refresh();
    }
    for (const fs of form.querySelectorAll('[data-loc-leagues]')) {
      const mine = fs.dataset.locLeagues === group;
      fs.disabled = !mine; // a disabled fieldset is neither shown nor sent
      fs.hidden = !mine;
      if (!mine) continue;
      const allowed = new Set((DATA.writableLeagues[group] || []).map(String));
      for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) box.disabled = !allowed.has(box.value);
      setLeagues(fs, (leagues || []).map(String));
    }
    // The More options as on the edit card: Test field for typed fields, Feature field for soccer.
    for (const n of form.querySelectorAll('[data-loc-typed-only]')) n.hidden = !typed;
    for (const n of form.querySelectorAll('[data-loc-soccer-only]')) n.hidden = group !== 'soccer';
    form.querySelector('[data-loc-more]').hidden = !typed;
  }

  /* The leagues set to the chosen soccer type ("Other" ticks none). */
  function tickTypeLeagues() {
    if (groupValue() !== 'soccer' || leaguesTouched) return;
    const want = Object.entries(DATA.leagueTypes).filter(([, t]) => t === typeValue()).map(([pk]) => pk);
    const fs = fieldset('soccer');
    setLeagues(fs, [...fs.querySelectorAll('input[name="leagues"]')].filter((b) => !b.disabled && want.includes(b.value)).map((b) => b.value));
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
    const typed = TYPED.includes(group);
    const typeLine = typed ? typeText() : '';
    const test = typed && form.querySelector('[data-loc-test]').checked;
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
    setGroup(groupValue(), null, []);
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
  window.RCJLocLeagues.wire(form);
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
    setGroup(groupValue(), v.table_type, v.leagues);
    tickTypeLeagues();
    if (!el.prefix.value) el.prefix.value = defaultPrefix();
    preview();
  }
  if (document.readyState === 'loading' || document.readyState === 'interactive') addEventListener('DOMContentLoaded', first);
  else first();
})();
