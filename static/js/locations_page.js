/* The Fields & rooms page's panel (templates/locations/page.html, core/views/locations.py).
 *
 * The calendar (calendar_app.js in venue mode) says which column was clicked with the
 * "rcj-calendar-column" event; this file opens that location in the panel: name, type (the
 * group's types; none for rooms), leagues (the group's pick list; none for rooms), where its
 * hours come from, and Save / Cancel / Delete. "+ Add fields" opens the same panel to add several
 * numbered fields or rooms, with a preview of the names. The panel is one plain form: the server
 * saves and shows the page again (on a refusal with the panel open on what was typed, #loc-data
 * "panel").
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
    group: $('[data-loc-group]'), name: $('[data-loc-name]'), type: $('[data-loc-type]'), typeRow: $('[data-loc-type-row]'),
    prefix: $('[data-loc-prefix]'), count: $('[data-loc-count]'), preview: $('[data-loc-preview]'),
    hours: $('[data-loc-hours]'), paint: $('[data-loc-paint]'), more: $('[data-loc-more]'), short: $('[data-loc-short]'),
    test: $('[data-loc-test]'), feature: $('[data-loc-feature]'),
    save: $('[data-loc-save]'), cancel: $('[data-loc-cancel]'), del: $('[data-loc-delete]'),
  };
  const cal = () => window.RCJCalendar;
  const TYPED = ['soccer', 'rescue'];
  let mode = null; // 'edit' | 'add' | null (closed)
  let prefixTouched = false;
  const digests = {}; // the hours each location had when the page loaded
  let leaguesTouched = false; // the user ticked leagues: a type change no longer re-ticks them
  let ticking = false; // our own pick-list changes are not the user's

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
      ticking = true;
      if (list && list.picklist) list.picklist.set(ticked);
      ticking = false;
    }
    $$('[data-loc-typed-only]').forEach((n) => off(n, !typed));
    $$('[data-loc-soccer-only]').forEach((n) => off(n, group !== 'soccer'));
  }

  /* The leagues set to the chosen soccer type ("Other" ticks none), as the old field form did
     (LF-05): on a new field until the user ticks leagues themselves, and with Reset at any time. */
  function tickTypeLeagues(always) {
    const group = mode === 'add' ? el.group.value : (LOC[el.pk.value] || {}).group;
    if (group !== 'soccer' || (!always && mode !== 'add')) return;
    const want = Object.entries(DATA.leagueTypes).filter(([, t]) => t === el.type.value).map(([pk]) => pk);
    const fs = soccerLeagues;
    ticking = true;
    for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) if (!box.disabled) box.checked = want.includes(box.value);
    const list = fs.querySelector('[data-picklist]');
    if (list && list.picklist) list.picklist.set([...fs.querySelectorAll('input[name="leagues"]:checked')].map((b) => b.value));
    ticking = false;
  }

  function showError(text) { el.error.textContent = text || ''; el.error.hidden = !text; }

  function open(next, loc, values, error) {
    mode = next;
    const add = next === 'add';
    $$('[data-loc-add-only]').forEach((n) => off(n, !add));
    $$('[data-loc-edit-only]').forEach((n) => off(n, add));
    el.group.disabled = !add; el.prefix.disabled = !add; el.count.disabled = !add;
    showError(error);
    const v = values || {};
    if (add) {
      el.action.value = 'add'; el.pk.value = '';
      el.title.textContent = 'Add fields';
      const groups = DATA.addGroups.map((g) => g.group);
      const preset = { soccer: 'soccer', rescue: 'rescue', rooms: 'room' }[cal() ? cal().show() : ''];
      el.group.value = v.group && groups.includes(v.group) ? v.group : groups.includes(preset) ? preset : groups[0];
      prefixTouched = !!v.prefix;
      el.count.value = v.count || '1';
      leaguesTouched = !!(v.leagues && v.leagues.length);
      setGroup(el.group.value, v.table_type, v.leagues, true);
      if (!leaguesTouched) tickTypeLeagues();
      el.prefix.value = v.prefix || defaultPrefix();
      el.save.textContent = 'Add';
      el.save.hidden = false; el.del.hidden = true; el.cancel.textContent = 'Cancel';
      preview();
    } else {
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
      el.save.textContent = 'Save';
      el.save.hidden = !writable; el.del.hidden = !writable;
      el.cancel.textContent = writable ? 'Cancel' : 'Close';
      el.del.dataset.confirmButton = 'Delete ' + loc.name + '? Its painted hours go with it. A field or room still used by a match, run or calendar item is not deleted.';
    }
    const wasHidden = panel.hidden;
    panel.hidden = false;
    if (wasHidden) relayout();
    if (add || !wasHidden) (add ? el.group : el.name).focus({ preventScroll: true });
    // Stacked under the calendar (a phone): bring it into view.
    requestAnimationFrame(() => { if (panel.getBoundingClientRect().top > innerHeight * 0.8) panel.scrollIntoView({ block: 'start', behavior: 'smooth' }); });
  }

  function close() {
    mode = null;
    panel.hidden = true;
    if (cal()) cal().selectColumn(null);
    relayout();
  }

  function hoursPaintable(id) {
    const t = cal() && cal().data().tables.find((x) => x.id === id);
    return !!(t && t.paintable);
  }

  function defaultPrefix() {
    const g = DATA.addGroups.find((x) => x.group === el.group.value);
    if (el.group.value === 'rescue' && el.type.selectedIndex >= 0) return el.type.options[el.type.selectedIndex].text;
    return g ? g.prefix : 'Field';
  }

  /* "Creates Line 4, Line 5 and Line 6": numbered on from the highest number in use, as the server does. */
  function preview() {
    const prefix = el.prefix.value.trim().replace(/\s+/g, ' ');
    const n = parseInt(el.count.value, 10);
    if (!prefix || !(n >= 1 && n <= DATA.maxBulk)) { el.preview.textContent = 'Enter a name start and how many (1 to ' + DATA.maxBulk + ').'; return; }
    const re = new RegExp('^' + prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ' (\\d+)$');
    const used = DATA.usedNames.map((x) => re.exec(x.trim())).filter(Boolean).map((m) => +m[1]);
    const start = (used.length ? Math.max(...used) : 0) + 1;
    const names = Array.from({ length: n }, (_, i) => prefix + ' ' + (start + i));
    const shown = names.length > 6 ? names.slice(0, 5).concat(['…', names[names.length - 1]]) : names;
    el.preview.textContent = 'Creates ' + shown.join(', ') + '.';
  }

  /* --- wiring --- */
  app.addEventListener('rcj-calendar-column', (e) => {
    const id = e.detail.id;
    if (id == null) { if (mode === 'edit') { mode = null; panel.hidden = true; relayout(); } return; }
    if (LOC[id]) open('edit', LOC[id]);
  });
  app.addEventListener('rcj-calendar-reload', (e) => { // painted hours: the note no longer says where they come from
    if (mode !== 'edit') return;
    const t = e.detail.data.tables.find((x) => String(x.id) === el.pk.value);
    if (t && digests[t.id] !== undefined && t.digest !== digests[t.id]) el.hours.textContent = 'Changed on the calendar just now.';
  });
  const addBtn = app.querySelector('[data-add-fields]');
  if (addBtn) addBtn.addEventListener('click', () => { if (cal()) cal().selectColumn(null); open('add'); });
  el.cancel.addEventListener('click', close);
  el.group.addEventListener('change', () => {
    leaguesTouched = false;
    setGroup(el.group.value, null, [], true);
    tickTypeLeagues();
    if (!prefixTouched) el.prefix.value = defaultPrefix();
    preview();
  });
  el.type.addEventListener('change', () => {
    if (mode !== 'add') return;
    if (!leaguesTouched) tickTypeLeagues();
    if (!prefixTouched) { el.prefix.value = defaultPrefix(); preview(); }
  });
  const soccerLeagues = form.querySelector('[data-loc-leagues="soccer"]');
  soccerLeagues.addEventListener('picklist:change', () => { if (!ticking) leaguesTouched = true; });
  soccerLeagues.addEventListener('change', (e) => { if (!ticking && e.target.name === 'leagues') leaguesTouched = true; });
  form.querySelector('[data-loc-reset]').addEventListener('click', () => { leaguesTouched = false; tickTypeLeagues(true); });
  el.prefix.addEventListener('input', () => { prefixTouched = true; preview(); });
  el.count.addEventListener('input', preview);
  el.save.addEventListener('click', () => { el.action.value = mode === 'add' ? 'add' : 'save'; });
  el.del.addEventListener('click', () => { el.action.value = 'delete'; });
  form.addEventListener('submit', () => { // the page's filters as they are now (they change in place)
    const now = new URLSearchParams(location.search);
    for (const keep of form.querySelectorAll('[data-loc-keep]')) keep.value = now.get(keep.dataset.locKeep) || '';
  });
  addEventListener('keydown', (e) => { if (e.key === 'Escape' && mode && !document.querySelector('dialog[open]') && !e.target.closest('[data-drop]')) close(); });

  /* --- the first state: a refused save or add, or ?location= (an old field link, a refused delete).
     After every deferred script ran, so the pick lists are set up. --- */
  function first() {
    if (cal()) for (const t of cal().data().tables) digests[t.id] = t.digest;
    const state = DATA.panel;
    if (state && state.mode === 'add') { open('add', null, state.values, state.error); return; }
    const id = state ? state.id : parseInt(DATA.selected, 10);
    if (!LOC[id]) return;
    if (cal()) cal().selectColumn(id);
    open('edit', LOC[id], state ? state.values : null, state ? state.error : '');
  }
  if (document.readyState === 'loading' || document.readyState === 'interactive') addEventListener('DOMContentLoaded', first);
  else first();
})();
