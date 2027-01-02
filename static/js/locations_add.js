/* The Add fields page (templates/locations/add.html, core.views.locations.FieldsAddView).
 *
 * The Type pick list and the leagues pick list follow the group; a soccer type ticks the leagues set
 * to it until the user ticks leagues themselves (LF-05). The names are numbered on from the
 * highest number in use, as the server does, or taken from the full names typed one per line, and drawn as dashed columns ("Line 3 (new)") on the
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
    prefix: $('[data-loc-prefix]'), count: $('[data-loc-count]'), names: $('[data-loc-names]'), preview: $('[data-loc-preview]'), day: $('[data-loc-day]'),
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
    window.RCJLocLeagues.setLeagues(fs, ticked);
    ticking = false;
  }

  function setGroup(group, type, leagues) {
    window.RCJLocLeagues.setGroup({
      root: form, typeRow: el.typeRow, group, type, picked: leagues,
      writableLeagues: DATA.writableLeagues, typedGroups: TYPED, hideLeagues: true, onSetLeagues: setLeagues,
    });
    form.querySelector('[data-loc-more]').hidden = !TYPED.includes(group);
  }

  /* The leagues set to the chosen soccer type ("Other" ticks none). */
  function tickTypeLeagues() {
    if (groupValue() !== 'soccer' || leaguesTouched) return;
    window.RCJLocLeagues.tickSoccerLeagues(fieldset('soccer'), DATA.leagueTypes, typeValue(), setLeagues);
  }

  function defaultPrefix() {
    const g = DATA.groups.find((x) => x.group === groupValue());
    if (groupValue() === 'rescue' && typeText()) return typeText();
    return g ? g.prefix : 'Field';
  }

  /* The full names typed, one per line (none from a calendar item: there is no box). */
  function typedNames() {
    if (!el.names) return [];
    return el.names.value.split('\n').map((x) => x.trim().replace(/\s+/g, ' ')).filter(Boolean);
  }

  /* The new names: the full names typed, else numbered on from the highest number in use; from a
     calendar item (exact) the one name as typed. */
  function names() {
    const lines = typedNames();
    if (lines.length) return lines.length <= DATA.maxBulk ? lines : null;
    const prefix = el.prefix.value.trim().replace(/\s+/g, ' ');
    if (DATA.exact) return prefix ? [prefix] : null;
    const n = parseInt(el.count.value, 10);
    if (!prefix || !(n >= 1 && n <= DATA.maxBulk)) return null;
    const re = new RegExp('^' + prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ' (\\d+)$', 'i');
    const used = DATA.usedNames.map((x) => re.exec(x.trim())).filter(Boolean).map((m) => +m[1]);
    const start = (used.length ? Math.max(...used) : 0) + 1;
    return Array.from({ length: n }, (_, i) => prefix + ' ' + (start + i));
  }

  /* Why Save refuses a soccer field's full name over its numbers, else '' (Field.clean, with the
     short name of core.fields.setup.full_name_short_name). A digit is any decimal digit, as on
     the server. The short name is the first DATA.maxShort characters and loses the number only
     when the last number ends after them and is longer than half of them; a short name that is
     taken gets a count, which is a number. */
  const DIGIT = /\p{Nd}/u;
  function numberRefusal(name) {
    const chars = [...name];
    let end = chars.length;
    while (end && !DIGIT.test(chars[end - 1])) end--;
    if (!end) return 'Field name must contain a number.';
    let start = end;
    while (start && DIGIT.test(chars[start - 1])) start--;
    const short = chars.slice(0, DATA.maxShort).join('');
    const cut = end > DATA.maxShort && end - start > Math.floor(DATA.maxShort / 2);
    return cut && !DIGIT.test(short) && !DATA.usedShortNames.includes(short) ? 'Field short name must contain a number.' : '';
  }

  /* What Save refuses among names taken as typed, in the server's words and order
     (core.fields.setup.add_fields): a name that is in the list twice, one already in use (but
     for case and runs of spaces), a name that is too long, and a soccer field's name or short
     name without a number. */
  function refusals(list, group) {
    // Python's casefold, nearly: "Straße 1" and "STRASSE 1" are one name. (The dotless ı is an i
    // here and not on the server; Save decides.)
    const key = (name) => name.toLowerCase().toUpperCase().toLowerCase();
    const quoted = (found) => found.map((name) => '“' + name + '”').join(', ');
    const stored = new Map(DATA.usedNames.map((name) => [key(name.trim().replace(/\s+/g, ' ')), name]));
    const seen = new Set(), twice = new Set(), taken = [], invalid = [];
    for (const name of list) {
      if (seen.has(key(name))) { twice.add(name); continue; }
      seen.add(key(name));
      const length = [...name].length;
      const numbers = group === 'soccer' ? numberRefusal(name) : '';
      if (length > DATA.maxName) invalid.push('“' + name + '”: Ensure this value has at most ' + DATA.maxName + ' characters (it has ' + length + ').');
      else if (numbers) invalid.push('“' + name + '”: ' + numbers);
      else if (stored.has(key(name))) taken.push(stored.get(key(name)));
    }
    const out = [];
    if (twice.size === 1) out.push(quoted([...twice]) + ' is in the list twice.');
    else if (twice.size) out.push('These names are in the list twice: ' + quoted([...twice]) + '.');
    if (taken.length === 1) out.push(quoted(taken) + ' is already in use; pick another name.');
    else if (taken.length) out.push('These names are already used here: ' + quoted(taken) + '.');
    return out.concat(invalid);
  }

  /* A refused save shows the page again with what was typed: nothing was added, so the line does
     not say "Creates" until something is changed. */
  let refused = !!form.querySelector('[data-loc-error]');
  form.addEventListener('input', () => { refused = false; }, true); // before the fields' own
  form.addEventListener('change', () => { refused = false; }, true);

  function preview() {
    const list = names();
    const group = groupValue();
    if (!list) {
      el.preview.textContent = DATA.exact ? 'Enter a name.'
        : typedNames().length ? 'Enter at most ' + DATA.maxBulk + ' names.'
        : 'Enter a name start and how many (1 to ' + DATA.maxBulk + ').';
      if (cal()) cal().setProposedColumns(group, []);
      return;
    }
    // Save adds all the names or none, so one refused name leaves no column to draw.
    const problems = refused || !(DATA.exact || typedNames().length) ? [] : refusals(list, group);
    const shown = list.length > 6 ? list.slice(0, 5).concat(['…', list[list.length - 1]]) : list;
    el.preview.textContent = refused ? 'Nothing was added: see the message above.'
      : problems.length ? 'Save would add nothing. ' + problems.join(' ')
      : 'Creates ' + shown.join(', ') + '.';
    el.preview.classList.toggle('text-danger', !!problems.length);
    if (problems.length) {
      if (cal()) cal().setProposedColumns(group, []);
      return;
    }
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
  if (el.names) el.names.addEventListener('input', preview);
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
