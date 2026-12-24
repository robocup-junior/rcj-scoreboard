/* The Fields & rooms page's edit card (templates/locations/page.html, core/views/locations.py).
 *
 * The calendar (calendar_core.js in venue mode) says which column was clicked with the
 * "rcj-calendar-column" event; this file opens that location in the card below the calendar:
 * name, type (the group's types; none for rooms), leagues (the group's compact Leagues drop-down,
 * locations_leagues.js; none for rooms), where its open and closed times come from (painting them
 * on the calendar saves each stroke at once), and Save / Cancel / Delete. The card is one plain
 * form: the server saves and shows the page again (on a refusal with the card open on what was
 * typed, #loc-data "panel"). "+ Add fields" is its own page (locations/add.html, locations_add.js).
 */
(() => {
  'use strict';
  const page = document.querySelector('[data-loc-page]');
  const app = document.getElementById('cal-app');
  if (!page || !app) return;
  const DATA = JSON.parse(document.getElementById('loc-data').textContent);
  const LOC = Object.fromEntries(DATA.locations.map((l) => [l.id, l]));
  const card = page.querySelector('[data-loc-panel]');
  const form = card.querySelector('[data-loc-form]');
  const $ = (s) => form.querySelector(s);
  const $$ = (s) => [...form.querySelectorAll(s)];
  const el = {
    title: $('[data-loc-title]'), error: $('[data-loc-error]'), action: $('[data-loc-action]'), pk: $('[data-loc-pk]'),
    name: $('[data-loc-name]'), typeRow: $('[data-loc-type-row]'),
    hours: $('[data-loc-hours]'), paint: $('[data-loc-paint]'), more: $('[data-loc-more]'), short: $('[data-loc-short]'),
    test: $('[data-loc-test]'), feature: $('[data-loc-feature]'),
    save: $('[data-loc-save]'), cancel: $('[data-loc-cancel]'), del: $('[data-loc-delete]'),
  };
  const cal = () => window.RCJCalendar;
  const leagues = window.RCJLocLeagues;
  const TYPED = ['soccer', 'rescue'];
  let shown = false; // the card shows a location
  let dirty = false; // something was typed or ticked in the card since it opened
  const digests = {}; // the times each location had when the page loaded

  const off = (node, hidden) => { node.hidden = hidden; };

  /* Tick ``ticked`` in a group's leagues drop-down and name them on its button. */
  function setLeagues(fs, ticked) {
    for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) box.checked = ticked.includes(box.value);
    const list = fs.querySelector('[data-picklist]');
    if (list && list.picklist) list.picklist.set(ticked);
    leagues.sync(fs.querySelector('[data-loc-leagues-drop]'));
  }

  /* The Type pick list (one per group, [data-loc-type]; only the group's own is shown and sent)
     and the leagues drop-down follow the group. */
  const typeValue = () => (el.typeRow.querySelector('[data-loc-type]:not([hidden]) input[type="radio"]:checked') || {}).value || '';
  function setGroup(group, type, picked, writable) {
    const typed = TYPED.includes(group);
    off(el.typeRow, !typed);
    for (const box of $$('[data-loc-type]')) {
      const mine = box.dataset.locType === group;
      const radios = [...box.querySelectorAll('input[type="radio"]')];
      box.hidden = !mine;
      for (const r of radios) r.disabled = !mine || !writable;
      if (!mine || !radios.length) continue;
      const want = type && radios.some((r) => r.value === type) ? type : radios[0].value;
      for (const r of radios) r.checked = r.value === want;
      const list = box.querySelector('[data-picklist]');
      if (list && list.picklist) list.picklist.refresh();
    }
    for (const fs of $$('[data-loc-leagues]')) {
      const mine = fs.dataset.locLeagues === group;
      fs.disabled = !mine; // a disabled fieldset is neither shown nor sent
      if (!mine) continue;
      const allowed = new Set((DATA.writableLeagues[group] || []).map(String));
      for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) box.disabled = !writable || !allowed.has(box.value);
      setLeagues(fs, (picked || []).map(String));
    }
    $$('[data-loc-typed-only]').forEach((n) => off(n, !typed));
    $$('[data-loc-soccer-only]').forEach((n) => off(n, group !== 'soccer'));
  }

  /* Reset: the leagues set to the chosen soccer type ("Other" ticks none), as the old field form
     did (LF-05). */
  function tickTypeLeagues() {
    if ((LOC[el.pk.value] || {}).group !== 'soccer') return;
    const want = Object.entries(DATA.leagueTypes).filter(([, t]) => t === typeValue()).map(([pk]) => pk);
    const fs = form.querySelector('[data-loc-leagues="soccer"]');
    setLeagues(fs, [...fs.querySelectorAll('input[name="leagues"]')].filter((b) => !b.disabled && want.includes(b.value)).map((b) => b.value));
  }

  function showError(text) { el.error.textContent = text || ''; el.error.hidden = !text; }

  function open(loc, values, error) {
    shown = true;
    showError(error);
    const v = values || {};
    const writable = loc.writable;
    el.action.value = 'save'; el.pk.value = loc.id;
    card.querySelector('[data-loc-token]').value = v.token != null ? v.token : loc.token;
    el.title.textContent = loc.name;
    el.name.value = v.name != null ? v.name : loc.name;
    el.short.value = v.short_name || loc.short;
    el.test.checked = v.is_test != null ? !!v.is_test : loc.test;
    el.feature.checked = v.feature_table != null ? !!v.feature_table : loc.feature;
    setGroup(loc.group, v.table_type || loc.type, v.leagues || loc.leagues, writable);
    el.hours.textContent = loc.hours;
    el.paint.textContent = writable && hoursPaintable(loc.id)
      ? 'Drag over this column on the calendar to paint when it is open or closed; each stroke is saved at once.'
      : 'Only organizers change the open and closed times.';
    for (const input of [el.name, el.short, el.test, el.feature]) input.disabled = !writable;
    el.save.hidden = !writable; el.del.hidden = !writable;
    el.cancel.textContent = writable ? 'Cancel' : 'Close';
    el.del.dataset.confirmButton = 'Delete ' + loc.name + '? Its painted times go with it. A field or room still used by a match, run or calendar item is not deleted.';
    card.hidden = false;
    fitWidth();
    // After the calendar redrew the picked column (and moved focus to its header).
    setTimeout(() => card.scrollIntoView({ block: 'start', behavior: 'smooth' }), 80);
    dirty = !!values; // a refused save shows what was typed: still unsaved
  }

  /* Leaving the card (another column, Escape) asks first when it has unsaved changes. */
  function mayLeave() {
    if (!shown || !dirty) return Promise.resolve(true);
    return rcj.dialog.confirm({
      title: 'Discard the changes to ' + el.title.textContent + '?',
      body: 'What you changed in the card is not saved.',
      action: 'Discard changes', cancel: 'Keep editing',
    });
  }

  function close() {
    shown = false;
    card.hidden = true;
    if (cal()) cal().selectColumn(null);
  }

  function hoursPaintable(id) {
    const t = cal() && cal().data().tables.find((x) => x.id === id);
    return !!(t && t.paintable);
  }

  /* --- wiring --- */
  leagues.wire(form);
  /* The card is as wide as the grid above it (which ends at its last column, or where it was
     dragged to). */
  function fitWidth() {
    const host = app.querySelector('[data-calendar-host]');
    if (host) card.style.maxWidth = host.offsetWidth + 'px';
  }
  const gridHost = app.querySelector('[data-calendar-host]');
  if (gridHost) new ResizeObserver(() => { if (!card.hidden) fitWidth(); }).observe(gridHost);
  // A pick list's search box has no name: typing a search changes nothing.
  for (const ev of ['input', 'change']) form.addEventListener(ev, (e) => { if (e.target.name) dirty = true; });
  form.addEventListener('picklist:change', () => { dirty = true; });
  app.addEventListener('rcj-calendar-column', async (e) => {
    const id = e.detail.id, was = shown ? +el.pk.value : null;
    if (id != null && id === was) return; // its own header: the card stays as it is
    if (!(await mayLeave())) { if (cal()) cal().selectColumn(was); return; }
    if (id == null) { if (shown) { shown = false; card.hidden = true; } return; }
    // A press while the question was open re-picked a column: the calendar follows the card.
    if (cal()) cal().selectColumn(id);
    if (LOC[id]) open(LOC[id]);
  });
  app.addEventListener('rcj-calendar-reload', (e) => { // painted times: the note no longer says where they come from
    if (!shown) return;
    const t = e.detail.data.tables.find((x) => String(x.id) === el.pk.value);
    if (t && digests[t.id] !== undefined && t.digest !== digests[t.id]) el.hours.textContent = 'Painted on the calendar just now (saved).';
  });
  const addLink = app.querySelector('a[data-add-fields]');
  if (addLink) addLink.addEventListener('click', () => { // the page's Day and Show as they are now
    const now = new URLSearchParams(location.search), keep = new URLSearchParams();
    for (const key of ['sport', 'show', 'day']) if (now.get(key)) keep.set(key, now.get(key));
    addLink.href = addLink.pathname + (keep.toString() ? '?' + keep : '');
  });
  el.cancel.addEventListener('click', close);
  form.querySelector('[data-loc-reset]').addEventListener('click', tickTypeLeagues);
  el.save.addEventListener('click', () => { el.action.value = 'save'; });
  el.del.addEventListener('click', () => { el.action.value = 'delete'; });
  form.addEventListener('submit', () => { // the page's filters as they are now (they change in place)
    const now = new URLSearchParams(location.search);
    for (const keep of form.querySelectorAll('[data-loc-keep]')) keep.value = now.get(keep.dataset.locKeep) || '';
  });
  addEventListener('keydown', async (e) => {
    if (e.key !== 'Escape' || !shown || document.querySelector('dialog[open]') || e.target.closest('[data-drop]')) return;
    if (await mayLeave()) close();
  });

  /* --- the first state: a refused save, or ?location= (an old field link, a refused delete).
     After every deferred script ran, so the pick lists are set up. --- */
  function first() {
    if (cal()) for (const t of cal().data().tables) digests[t.id] = t.digest;
    const state = DATA.panel;
    const id = state ? state.id : parseInt(DATA.selected, 10);
    if (!LOC[id]) return;
    if (cal()) cal().selectColumn(id);
    open(LOC[id], state ? state.values : null, state ? state.error : '');
  }
  if (document.readyState === 'loading' || document.readyState === 'interactive') addEventListener('DOMContentLoaded', first);
  else first();
})();
