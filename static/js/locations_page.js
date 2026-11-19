/* The Fields & rooms page's panel (templates/locations/page.html, core/views/locations.py).
 *
 * The calendar (calendar_app.js in venue mode) says which column was clicked with the
 * "rcj-calendar-column" event; this file opens that location in the panel: name, type (the
 * group's types; none for rooms), leagues (the group's pick list; none for rooms), where its
 * hours come from, and Save / Cancel / Delete. The panel is one plain form: the server saves and
 * shows the page again (on a refusal with the panel open on what was typed, #loc-data "panel").
 * "+ Add fields" is its own page (locations/add.html, locations_add.js).
 */
(() => {
  'use strict';
  const page = document.querySelector('[data-loc-page]');
  const app = document.getElementById('cal-app');
  if (!page || !app) return;
  const DATA = JSON.parse(document.getElementById('loc-data').textContent);
  const LOC = Object.fromEntries(DATA.locations.map((l) => [l.id, l]));
  const panel = page.querySelector('[data-loc-panel]');
  const form = panel.querySelector('[data-loc-form]');
  const $ = (s) => form.querySelector(s);
  const $$ = (s) => [...form.querySelectorAll(s)];
  const el = {
    title: $('[data-loc-title]'), error: $('[data-loc-error]'), action: $('[data-loc-action]'), pk: $('[data-loc-pk]'),
    name: $('[data-loc-name]'), type: $('[data-loc-type]'), typeRow: $('[data-loc-type-row]'),
    hours: $('[data-loc-hours]'), paint: $('[data-loc-paint]'), more: $('[data-loc-more]'), short: $('[data-loc-short]'),
    test: $('[data-loc-test]'), feature: $('[data-loc-feature]'),
    save: $('[data-loc-save]'), cancel: $('[data-loc-cancel]'), del: $('[data-loc-delete]'),
  };
  const cal = () => window.RCJCalendar;
  const TYPED = ['soccer', 'rescue'];
  let shown = false; // the panel shows a location
  const digests = {}; // the hours each location had when the page loaded

  const off = (node, hidden) => { node.hidden = hidden; };
  function relayout() { requestAnimationFrame(() => { if (cal()) cal().relayout(); }); }

  /* The type select and the leagues pick list follow the group. */
  function setGroup(group, type, leagues, writable) {
    const typed = TYPED.includes(group);
    off(el.typeRow, !typed);
    el.type.disabled = !typed;
    el.type.replaceChildren(...(typed ? DATA.types[group] : []).map(([code, label]) => new Option(label, code)));
    if (typed) el.type.value = type && DATA.types[group].some(([c]) => c === type) ? type : DATA.types[group][0][0];
    const ticked = (leagues || []).map(String);
    for (const fs of $$('[data-loc-leagues]')) {
      const mine = fs.dataset.locLeagues === group;
      fs.disabled = !mine; // a disabled fieldset is neither shown nor sent
      if (!mine) continue;
      const list = fs.querySelector('[data-picklist]');
      const allowed = new Set((DATA.writableLeagues[group] || []).map(String));
      for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) {
        box.disabled = !writable || !allowed.has(box.value);
        box.checked = ticked.includes(box.value);
      }
      if (list && list.picklist) list.picklist.set(ticked);
    }
    $$('[data-loc-typed-only]').forEach((n) => off(n, !typed));
    $$('[data-loc-soccer-only]').forEach((n) => off(n, group !== 'soccer'));
  }

  /* Reset: the leagues set to the chosen soccer type ("Other" ticks none), as the old field form
     did (LF-05). */
  function tickTypeLeagues() {
    if ((LOC[el.pk.value] || {}).group !== 'soccer') return;
    const want = Object.entries(DATA.leagueTypes).filter(([, t]) => t === el.type.value).map(([pk]) => pk);
    const fs = form.querySelector('[data-loc-leagues="soccer"]');
    for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) if (!box.disabled) box.checked = want.includes(box.value);
    const list = fs.querySelector('[data-picklist]');
    if (list && list.picklist) list.picklist.set([...fs.querySelectorAll('input[name="leagues"]:checked')].map((b) => b.value));
  }

  function showError(text) { el.error.textContent = text || ''; el.error.hidden = !text; }

  function open(loc, values, error) {
    shown = true;
    showError(error);
    const v = values || {};
    const writable = loc.writable;
    el.action.value = 'save'; el.pk.value = loc.id;
    el.title.textContent = loc.name;
    el.name.value = v.name != null ? v.name : loc.name;
    el.short.value = v.short_name || loc.short;
    el.test.checked = v.is_test != null ? !!v.is_test : loc.test;
    el.feature.checked = v.feature_table != null ? !!v.feature_table : loc.feature;
    setGroup(loc.group, v.table_type || loc.type, v.leagues || loc.leagues, writable);
    el.hours.textContent = loc.hours;
    el.paint.textContent = writable && hoursPaintable(loc.id)
      ? 'Paint on the calendar to change: drag over this column, Open or Closed as set above the calendar.'
      : 'Only organizers change the hours.';
    for (const input of [el.name, el.type, el.short, el.test, el.feature]) input.disabled = !writable || (input === el.type && !TYPED.includes(loc.group));
    el.save.hidden = !writable; el.del.hidden = !writable;
    el.cancel.textContent = writable ? 'Cancel' : 'Close';
    el.del.dataset.confirmButton = 'Delete ' + loc.name + '? Its painted hours go with it. A field or room still used by a match, run or calendar item is not deleted.';
    const wasHidden = panel.hidden;
    panel.hidden = false;
    if (wasHidden) relayout();
    else el.name.focus({ preventScroll: true });
    // Stacked under the calendar (a phone): bring it into view.
    requestAnimationFrame(() => { if (panel.getBoundingClientRect().top > innerHeight * 0.8) panel.scrollIntoView({ block: 'start', behavior: 'smooth' }); });
  }

  function close() {
    shown = false;
    panel.hidden = true;
    if (cal()) cal().selectColumn(null);
    relayout();
  }

  function hoursPaintable(id) {
    const t = cal() && cal().data().tables.find((x) => x.id === id);
    return !!(t && t.paintable);
  }

  /* --- wiring --- */
  app.addEventListener('rcj-calendar-column', (e) => {
    const id = e.detail.id;
    if (id == null) { if (shown) { shown = false; panel.hidden = true; relayout(); } return; }
    if (LOC[id]) open(LOC[id]);
  });
  app.addEventListener('rcj-calendar-reload', (e) => { // painted hours: the note no longer says where they come from
    if (!shown) return;
    const t = e.detail.data.tables.find((x) => String(x.id) === el.pk.value);
    if (t && digests[t.id] !== undefined && t.digest !== digests[t.id]) el.hours.textContent = 'Changed on the calendar just now.';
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
  addEventListener('keydown', (e) => { if (e.key === 'Escape' && shown && !document.querySelector('dialog[open]') && !e.target.closest('[data-drop]')) close(); });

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
