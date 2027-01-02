/* The calendar item page (P-C16; add and edit): the form places the items, the small calendar
 * in "When and where" (mini_calendar.js) draws them as a proposed layer, the user drags and resizes them
 * there or types the Day and From-to, and Save sends them back as items_json. Placing is done by
 * the server (core/team_events/plan.py): one request per change. The cards draw their choices as chips
 * over the form's own pick lists (categories, locations, people, who it is for). */
(function () {
  const form = document.getElementById('add-events-form');
  if (!form) return;
  const $ = (s, r) => (r || form).querySelector(s), $$ = (s, r) => [...(r || form).querySelectorAll(s)];
  const field = (n) => form.elements.namedItem(n); // "length" must not read the collection's length.
  const edit = form.dataset.edit === '1', excludeEvent = form.dataset.excludeEvent || '';
  const val = (n) => (field(n) ? field(n).value : '');
  const out = field('items_json');
  const CSRF = form.querySelector('[name=csrfmiddlewaretoken]').value;
  let timer = 0, seq = 0;
  // Where a single item is pinned (a drag on a table, the Day and From typed, a drag in the small
  // calendar): the server places it exactly there until "Schedule the calendar items" is pressed.
  let day0 = form.dataset.prefillDay || '', start0 = form.dataset.prefillStart || '';
  let useDrag = !!(day0 && start0);
  form.classList.add('js');

  const checked = (n) => [...form.querySelectorAll('[name="' + n + '"]')].filter((x) => x.checked).map((x) => x.value);
  const audienceValues = () => [...new Set([...form.querySelectorAll('[data-audience-tree] input[type="checkbox"][name="audience"]')].filter((x) => x.checked).map((x) => x.value)
    .concat([...form.querySelectorAll('input[data-aud-contact]')].filter((x) => !x.disabled).map((x) => x.value)))];
  // The event categories are a pick list of checkboxes; the first ticked one gives the defaults.
  const kindValue = () => checked('categories')[0] || '';
  const mode = () => (edit ? 'once' : checked('when')[0] || 'once');
  // One slot per team: the teams picked in the Teams pick list. Until the user picks there, the
  // teams of "Who it is for" are planned and ticked in it.
  const slotPick = $('[data-slot-pick] [data-picklist]');
  let slotTouched = checked('slot_teams').length > 0, slotSync = false;
  const slotTeams = () => (mode() === 'per_team' && slotTouched ? checked('slot_teams').map(Number) : null);
  function body() {
    const b = { mode: mode(), name: field('name').value, kind: kindValue(), categories: checked('categories'), length: val('length'), instances: val('instances'),
      tables: checked('tables'), audience: audienceValues(), scheduling: val('scheduling') };
    const teams = slotTeams();
    if (teams) { delete b.audience; b.teams = teams; }
    if (useDrag) { b.day = day0; b.start = start0; }
    if (edit && excludeEvent) b.exclude_event = +excludeEvent;
    return b;
  }
  // A request that gets no answer (offline, the server restarting) reads as a failed one, never
  // as a "Placing…" that stays.
  async function post(url, payload) {
    let r;
    try {
      r = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF, Accept: 'application/json' }, body: JSON.stringify(payload) });
    } catch (e) {
      return { status: 0, json: { error: gettext('The server could not be reached. Try again in a moment.') } };
    }
    let j = {}; try { j = await r.json(); } catch (e) { j = { error: interpolate(gettext('The server answered %(status)s.'), { status: r.status }, true) }; }
    return { status: r.status, json: j };
  }
  const cal = () => window.RCJCalendar;
  const mini = () => window.RCJMini;
  const hh = (m) => String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  const minutes = (v) => (/^\d{2}:\d{2}/.test(v || '') ? +v.slice(0, 2) * 60 + +v.slice(3, 5) : null);

  /* ---- the items: the small calendar, the checks, the Day and From-to ---- */
  const checksNone = $('[data-checks-none]'), serverChecks = checksNone ? checksNone.hidden : false;
  function show(items) {
    const proposed = items.map((i, n) => ({ id: -(n + 1), name: i.name, day: i.day, start: i.s, end: i.e, tables: i.tables, level: i.level, reasons: i.reasons, team: i.team }));
    if (mini()) mini().show(proposed);
    out.value = JSON.stringify(items.map((i) => ({ start: i.start, end: i.end, tables: i.tables, team: i.team, name: i.name })));
    const w = $('[data-proposed-warnings]'), ul = $('ul', w), bad = items.filter((i) => i.level !== 'ok');
    ul.replaceChildren();
    for (const i of bad) for (const r of i.reasons) { const li = document.createElement('li'); li.textContent = i.name + ': ' + r; ul.append(li); }
    const n = bad.reduce((a, i) => a + i.reasons.length, 0);
    w.hidden = !n; $('[data-proposed-count]', w).textContent = interpolate(ngettext('%(count)s warning', '%(count)s warnings', n), { count: n }, true) + ' ';
    if (checksNone) checksNone.hidden = serverChecks || n > 0;
    const placed = $('[data-place-status]'); if (placed) placed.textContent = items.length
      ? interpolate(ngettext('%(count)s calendar item scheduled', '%(count)s calendar items scheduled', items.length), { count: items.length }, true) : '';
    const line = $('[data-edit-line]');
    if (line && items[0]) line.textContent = editLine(items[0]);
    if (items.length === 1) fillWhen(items[0]);
  }
  function editLine(i) { // i: a placed item (s, e) or a proposed one (start, end)
    const d = new Date(i.day + 'T12:00:00'), names = cal() ? cal().data().tables : [];
    const where = (i.tables || []).map((t) => (names.find((x) => x.id === +t) || {}).name).filter(Boolean);
    const when = RCJLocalTime.stamp(d).replace(RCJLocalTime.clock(d), hh(i.s ?? i.start) + '–' + hh(i.e ?? i.end));
    return when + ' · ' + (where.length ? where.join(', ') : gettext('no location')) + ' · ' + gettext('or drag or resize it in the small calendar');
  }
  function fromCalendar() { // the user dragged or resized something
    return cal().proposed().map((p) => ({ name: p.name, start: p.day + 'T' + hh(p.start), end: p.day + 'T' + hh(p.end), tables: p.tables, team: p.team || null }));
  }
  // A placement or a check the server could not answer says so in the Checks box.
  const checkError = $('[data-check-error]');
  function failed(text) { if (checkError) { checkError.textContent = text || ''; checkError.hidden = !text; } }
  async function place() {
    const my = ++seq, status = $('[data-place-status]');
    const payload = body();
    if (payload.teams && !payload.teams.length) { // no team picked: nothing to plan (no teams would mean every team)
      failed(''); countSlots(); show([]); status.textContent = gettext('Pick the teams that each get a slot.'); return;
    }
    status.textContent = gettext('Placing…');
    const r = await post(form.dataset.planUrl, payload);
    if (my !== seq) return;
    if (r.status !== 200 || !Array.isArray(r.json.items)) {
      const text = r.json.error || gettext('Could not schedule the calendar items.');
      status.textContent = text; failed(text); return;
    }
    failed('');
    syncTeams(r.json.teams); show(r.json.items);
    if (mode() === 'per_team' && !r.json.items.length) status.textContent = gettext('Pick the teams that each get a slot.');
    if (mode() !== 'once') useDrag = false;
  }
  async function reprobe() {
    const items = fromCalendar(), my = ++seq;
    const r = await post(form.dataset.probeUrl, Object.assign(body(), { items }));
    if (my !== seq) return;
    if (r.status !== 200 || !Array.isArray(r.json.items)) {
      const reason = r.json.error || interpolate(gettext('the server answered %(status)s.'), { status: r.status }, true);
      failed(interpolate(gettext('The warnings could not be checked: %(reason)s Saving checks again.'), { reason: reason }, true)); return;
    }
    failed('');
    show(r.json.items);
  }
  // Before the user picks, the Teams pick list shows the teams "Who it is for" planned.
  function syncTeams(teams) {
    if (mode() === 'per_team' && !slotTouched && slotPick && slotPick.picklist) {
      slotSync = true; slotPick.picklist.set((teams || []).map((t) => t.id)); slotSync = false;
    }
    countSlots();
  }
  function countSlots() {
    const count = $('[data-slot-count]'); if (!count) return;
    const n = checked('slot_teams').length;
    count.textContent = interpolate(ngettext('%(count)s team → %(count)s slot.', '%(count)s teams → %(count)s slots.', n), { count: n }, true);
  }
  if (slotPick) slotPick.addEventListener('picklist:change', () => { if (slotSync) return; slotTouched = true; countSlots(); schedule(); });
  const schedule = () => { clearTimeout(timer); timer = setTimeout(edit ? reprobe : place, 400); };

  /* The Day and From-to of a single item: what is typed is what Save sends (items_json is
     written at once; only the warnings wait for the server), the small calendar follows, and
     the item's place fills them in. From not before To says so and blocks Save. */
  const dayIn = $('[data-item-day]'), fromIn = $('[data-item-from]'), toIn = $('[data-item-to]');
  const whenError = $('[data-when-error]');
  let whenBad = false;
  const setIn = (el, v) => { if (el && el.value !== v) el.value = v; };
  function fillWhen(i) { setIn(dayIn, i.day); setIn(fromIn, hh(i.s)); setIn(toIn, hh(i.e)); whenProblem(''); }
  function whenProblem(text) {
    whenBad = !!text;
    if (whenBad) { ++seq; clearTimeout(timer); } // no answer may overwrite what is being typed
    if (whenError) { whenError.textContent = text; whenError.hidden = !text; }
    for (const el of [dayIn, fromIn, toIn]) if (el) el.classList.toggle('is-invalid', !!text);
  }
  function typedWhen() {
    const d = dayIn.value, s = minutes(fromIn.value), e = minutes(toIn.value);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d) || s == null || e == null) { whenProblem(gettext('Give a day, a From and a To.')); return; }
    if (e <= s) { whenProblem(gettext('From must be before To.')); return; }
    whenProblem('');
    ++seq; // an answer still on its way is about the old time
    const p = cal().proposed()[0] || { id: -1, name: field('name').value, tables: checked('tables').map(Number), team: null };
    const item = Object.assign({}, p, { day: d, start: s, end: e });
    mini().show([item]);
    out.value = JSON.stringify([{ start: d + 'T' + hh(s), end: d + 'T' + hh(e), tables: item.tables || [], team: item.team || null, name: item.name || field('name').value }]);
    const line = $('[data-edit-line]'); if (line) line.textContent = editLine({ day: d, s, e, tables: item.tables });
    if (!edit) { day0 = d; start0 = hh(s); useDrag = true; if (field('length')) field('length').value = String(e - s); }
    schedule();
  }
  for (const el of [dayIn, fromIn, toIn]) if (el) { el.addEventListener('input', typedWhen); el.addEventListener('change', typedWhen); }

  function syncMode() {
    const m = mode();
    for (const el of $$('[data-when-field="instances"]')) el.hidden = m !== 'multiple';
    const teams = $('[data-slot-teams]'); if (teams) teams.hidden = m !== 'per_team';
    const once = $('[data-when-once]'); if (once) once.hidden = m !== 'once';
    if (m !== 'once' && whenBad) whenProblem(''); // the Day and From-to are hidden: their error must not block Save
  }
  for (const n of ['name', 'length', 'instances']) if (field(n)) field(n).addEventListener('input', () => { syncMode(); schedule(); });
  form.addEventListener('change', (e) => { if (e.target && e.target.name === 'categories') { syncMode(); schedule(); } });
  $$('[name="when"]').forEach((e) => e.addEventListener('change', () => { useDrag = false; syncMode(); schedule(); }));
  $$('[name="scheduling"]').forEach((e) => e.addEventListener('change', () => { syncMode(); schedule(); }));
  const locList = $('[data-loc-pick] [data-picklist]');
  let locSync = false; // the pick list follows a drag: the dragged items stay, nothing is placed again
  // A tick, Clear or a room added in another tab must reach Save before the next placement.
  if (locList) locList.addEventListener('picklist:change', (e) => {
    if (locSync || (e.detail && e.detail.name !== 'tables')) return;
    ++seq; // an older placement or check must not restore the previous locations
    if (mode() === 'per_team') {
      // Only the planner can assign a room to each team. Don't submit the old assignments.
      show([]);
    } else if (out.value && out.value !== '[]') {
      const tables = checked('tables').map(Number);
      // Keep the original timestamps: the small calendar clips an overnight item at midnight.
      const items = JSON.parse(out.value);
      for (const item of items) item.tables = tables;
      out.value = JSON.stringify(items);
      if (cal()) {
        const shown = cal().proposed();
        for (const item of shown) item.tables = tables;
        mini().show(shown);
      }
    }
    schedule();
  });
  const tree = $('[data-audience-tree]');
  if (tree) for (const ev of ['change', 'picklist:change']) tree.addEventListener(ev, schedule);
  const placeBtn = $('[data-place]'); if (placeBtn) placeBtn.addEventListener('click', () => { useDrag = false; place(); });
  // A drag in the small calendar: a single item's location follows into the Location pick list.
  window.addEventListener('rcj-proposed-change', (e) => {
    const items = e.detail.items;
    if (items.length === 1) {
      const p = items[0], want = (p.tables || []).map(String), list = $('[data-loc-pick] [data-picklist]');
      if (list && list.picklist && want.join() !== checked('tables').join()) { locSync = true; list.picklist.set(want); locSync = false; drawLocations(); }
      if (!edit && mode() === 'once') { day0 = p.day; start0 = hh(p.start); useDrag = true; if (field('length')) field('length').value = String(p.end - p.start); }
    }
    reprobe();
  });
  form.addEventListener('submit', (e) => {
    if (whenBad) { e.preventDefault(); if (whenError) { whenError.scrollIntoView({ block: 'center' }); } (fromIn || dayIn).focus(); return; }
    if (!out.value || out.value === '[]') { e.preventDefault(); const st = $('[data-place-status]'); if (st) st.textContent = gettext('Schedule the calendar items first.'); }
  });
  syncMode();
  // First paint: a server-side retry keeps its items, otherwise place from what the form says.
  if (out.value && out.value !== '[]') {
    try { const items = JSON.parse(out.value).map((i) => ({ ...i, day: i.start.slice(0, 10), s: +i.start.slice(11, 13) * 60 + +i.start.slice(14, 16), e: +i.end.slice(11, 13) * 60 + +i.end.slice(14, 16), level: 'ok', reasons: [] })); show(items); reprobe(); } catch (e) { place(); }
  } else if (!edit) place();

  /* ---- chips over the pick lists ---- */
  function chip(text, o) {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'item-chip' + (o.cls ? ' ' + o.cls : '');
    if (o.colour) b.style.setProperty('--chip', o.colour);
    b.textContent = text;
    if (o.label) b.setAttribute('aria-label', o.label);
    if (o.expanded != null) b.setAttribute('aria-expanded', o.expanded ? 'true' : 'false');
    b.addEventListener('click', o.click);
    return b;
  }
  const tick = (box, on) => { box.checked = on; box.dispatchEvent(new Event('change', { bubbles: true })); };
  const removeLabel = (name) => interpolate(gettext('Remove %(name)s'), { name: name }, true);
  const labelOf = (box) => { const row = box.closest('[data-pl-row]'); const l = row && row.querySelector('label'); return l ? l.textContent.trim() : box.value; };
  // "+ more", "? pick": open the pick list below the chips (its search box first), or close it.
  function opener(details, text, cls) {
    return chip(details.open ? gettext('Close the list') : text, { cls: 'add' + (cls ? ' ' + cls : ''), expanded: details.open, click: () => {
      details.open = !details.open;
      if (details.open) { const s = details.querySelector('.pl-search, input:not([type=hidden])'); if (s) s.focus(); }
    } });
  }
  function redrawOn(details, draw) { if (details) details.addEventListener('toggle', draw); }

  /* What: the categories, the ones picked filled in their colour (the calendar's when none is set). */
  const catNode = document.getElementById('category-info');
  let CAT = {}; try { CAT = JSON.parse(catNode ? catNode.textContent : '{}'); } catch (e) { CAT = {}; }
  const KIND_HUE = { lunch: 'hsl(38 85% 50%)', ceremony: 'hsl(330 45% 50%)', award: 'hsl(330 45% 50%)', briefing: 'hsl(205 50% 50%)', recap: 'hsl(205 50% 50%)' };
  const catColour = (k) => (CAT[k] && /^#[0-9a-f]{6}$/i.test(CAT[k].colour) ? CAT[k].colour : KIND_HUE[k] || 'hsl(260 25% 50%)');
  const catPick = $('[data-cat-pick]'), catChips = $('[data-cat-chips]');
  function drawCategories() {
    if (!catChips) return;
    const boxes = $$('input[name="categories"]', catPick), on = boxes.filter((b) => b.checked);
    catChips.replaceChildren(
      ...on.map((b) => chip(labelOf(b) + ' ×', { cls: 'on', colour: catColour(b.value), label: removeLabel(labelOf(b)), click: () => tick(b, false) })),
      ...boxes.filter((b) => !b.checked).slice(0, 4).map((b) => chip(labelOf(b), { label: interpolate(gettext('Add %(name)s'), { name: labelOf(b) }, true), click: () => tick(b, true) })),
      opener(catPick, gettext('+ more')));
  }
  form.addEventListener('change', (e) => { if (e.target && e.target.name === 'categories') drawCategories(); });
  if (catPick) catPick.addEventListener('picklist:change', drawCategories);
  redrawOn(catPick, drawCategories);
  drawCategories();

  /* When and where: the locations picked. */
  const locPick = $('[data-loc-pick]'), locChips = $('[data-loc-chips]');
  function drawLocations() {
    if (!locChips) return;
    const on = $$('input[name="tables"]', locPick).filter((b) => b.checked);
    const chips = on.map((b) => { const name = labelOf(b); return chip(name + ' ×', { cls: 'on loc', label: removeLabel(name), click: () => tick(b, false) }); });
    if (!chips.length) { const none = document.createElement('span'); none.className = 'item-none'; none.textContent = gettext('No location: the item sits in the Calendar items lane.'); chips.push(none); }
    locChips.replaceChildren(...chips, opener(locPick, gettext('+ add location')));
  }
  form.addEventListener('change', (e) => { if (e.target && e.target.name === 'tables') drawLocations(); });
  if (locPick) locPick.addEventListener('picklist:change', drawLocations);
  redrawOn(locPick, drawLocations);
  drawLocations();

  /* A location the search does not find: a warning, and (for who may add rooms) "Set up “X”…",
     which opens the room page in a new tab with the name as typed (FieldsAddView, from=item). Its
     Save posts the new room back here ("rcj:location-added"): it is added to the list and ticked,
     and the answer ("rcj:location-taken") closes the tab. The item page loaded again meanwhile
     does not know that tab and does not answer: the tab stays on Saved, with its link back.
     Nothing on this page is left; the small calendar's locations are fetched again, so the item
     shows in the new room's column. Every tab set up from this page counts, not only the last
     one opened. */
  const missing = $('[data-loc-missing]');
  const roomTabs = new Set();
  // The small calendar knew only the locations the page came with: fetch them again and redraw
  // what is shown now (a placement or a drag made meanwhile stays as it is).
  async function newLocations() {
    if (!cal() || !mini() || !(await cal().reload())) return;
    const shown = cal().proposed();
    mini().show(shown);
    const line = $('[data-edit-line]');
    if (line && shown[0]) line.textContent = editLine(shown[0]);
  }
  function drawMissing() {
    if (!missing || !locList || !locList.picklist) return;
    const q = locList.picklist.query();
    const found = $$('[data-pl-row]', locList).some((r) => !r.hidden);
    missing.hidden = !q || found;
    if (missing.hidden) return;
    const setup = $('[data-loc-setup]', missing);
    $('[data-loc-missing-text]', missing).textContent = interpolate(setup
      ? gettext('No location called “%(name)s”. Check the spelling, or set it up as a new location.')
      : gettext('No location called “%(name)s”. Check the spelling, or ask a host to set it up on the Fields & rooms page.'), { name: q }, true);
    if (setup) setup.textContent = interpolate(gettext('Set up “%(name)s”…'), { name: q }, true);
  }
  if (missing && locList) {
    locList.addEventListener('picklist:search', drawMissing);
    const setup = $('[data-loc-setup]', missing);
    if (setup) setup.addEventListener('click', () => {
      const url = new URL(missing.dataset.setupUrl, location.href);
      url.searchParams.set('name', locList.picklist.query());
      url.searchParams.set('next', location.pathname + location.search);
      const tab = window.open(url.toString(), '_blank');
      if (tab) roomTabs.add(tab);
    });
    window.addEventListener('message', (e) => {
      const d = e.data || {};
      if (e.origin !== location.origin || !roomTabs.has(e.source) || d.type !== 'rcj:location-added') return;
      roomTabs.delete(e.source);
      locList.picklist.add(String(d.id), String(d.label), missing.dataset.heading || '');
      e.source.postMessage({ type: 'rcj:location-taken', id: d.id }, location.origin); // it closes
      drawMissing();
      newLocations();
      const note = $('[data-loc-added]') || document.createElement('div');
      note.className = 'form-text'; note.setAttribute('data-loc-added', ''); note.setAttribute('role', 'status');
      note.textContent = interpolate(gettext('%(name)s added and ticked.'), { name: d.label }, true);
      if (!note.parentNode) locChips.after(note);
    });
  }

  /* Who it is for: what is ticked (a ticked group stands for everything under it), the people
     added, and the live "This will tell" line under them. */
  const audPick = $('[data-aud-pick]'), audChips = $('[data-aud-chips]');
  const liveSlot = $('[data-aud-live-slot]'), live = $('[data-aud-live]');
  if (liveSlot && live) liveSlot.append(live);
  function covered(box) { // under a ticked heading of the value-mode tree
    let g = box.closest('[data-pl-group]');
    if (g && box.closest('[data-pl-head]') === g.querySelector(':scope > [data-pl-head]')) g = g.parentElement.closest('[data-pl-group]');
    for (; g; g = g.parentElement.closest('[data-pl-group]')) {
      const head = g.querySelector(':scope > [data-pl-head] input[name="audience"]');
      if (head && head.checked) return true;
    }
    return false;
  }
  function drawAudience() {
    if (!audChips || !tree) return;
    const seen = new Set(), chips = [];
    for (const b of $$('input[type="checkbox"][name="audience"]', tree)) {
      if (!b.checked || seen.has(b.value) || covered(b)) continue;
      seen.add(b.value);
      const head = b.closest('[data-pl-head]'), name = head ? head.querySelector('.pl-title').textContent.trim() : labelOf(b);
      chips.push(chip(name + ' ×', { cls: 'on', label: removeLabel(name), click: () => { touched.audience = true; tick(b, false); drawAudience(); } }));
    }
    if (!chips.length) { const none = document.createElement('span'); none.className = 'item-none'; none.textContent = gettext('Nobody yet.'); chips.push(none); }
    audChips.replaceChildren(...chips, opener(audPick, gettext('+ search or pick to add')));
  }
  if (tree) for (const ev of ['change', 'picklist:change']) tree.addEventListener(ev, drawAudience);
  redrawOn(audPick, drawAudience);
  drawAudience();

  /* People (#553): per role a chip for each person picked and an amber "? pick" for each seat
     the first category still needs; roles nobody is needed for and nobody holds here wait
     under "Other roles". */
  const people = $('[data-people]'), neededBox = $('[data-people-needed]'), moreBox = $('[data-people-more]');
  const roles = people ? $$('[data-people-role]', people) : [];
  roles.forEach((r, i) => { r.dataset.order = i; });
  function drawRole(role, need) {
    const box = $('[data-role-chips]', role), pick = $('[data-role-pick]', role);
    $('[data-need-hint]', role).textContent = need ? interpolate(gettext('needs %(count)s'), { count: need }, true) : '';
    if (!box || !pick) return;
    const on = $$('input[name="person"]', pick).filter((b) => b.checked);
    const chips = on.map((b) => chip(labelOf(b) + ' ×', { cls: 'on', label: removeLabel(labelOf(b)), click: () => tick(b, false) }));
    for (let i = on.length; i < need; i++) chips.push(opener(pick, gettext('? pick'), 'missing'));
    if (on.length >= need) chips.push(opener(pick, gettext('+ add')));
    box.replaceChildren(...chips);
  }
  function drawPeople() {
    if (!people) return;
    const k = kindValue();
    for (const role of roles) {
      const need = JSON.parse(role.dataset.needs || '{}')[k] || 0;
      const seated = $$('input[name="person"]', role).some((b) => b.checked);
      const home = need || seated ? neededBox : moreBox;
      if (role.parentElement !== home) {
        const after = [...home.querySelectorAll(':scope > [data-people-role]')].find((x) => +x.dataset.order > +role.dataset.order);
        home.insertBefore(role, after || null);
      }
      drawRole(role, need);
    }
    if (moreBox) moreBox.hidden = !moreBox.querySelector('[data-people-role]');
  }
  if (people) {
    people.addEventListener('change', drawPeople);
    people.addEventListener('picklist:change', drawPeople);
    people.addEventListener('toggle', drawPeople, true);
    form.addEventListener('change', (e) => { if (e.target && e.target.name === 'categories') drawPeople(); });
    drawPeople();
  }

  /* The category presets the form (until the user picks something else): its default Scheduling
   * (event_labels.js), Public, and who it is for. The "from <category>" lines say where each
   * value came from. */
  let touched = { audience: edit, public: edit }; // an event being edited keeps what it has
  const publicBox = form.querySelector('input[type=checkbox][name=public]');
  function fromLines() {
    const c = CAT[kindValue()];
    if (!c) return;
    const s = $('[data-from-scheduling]'); if (s) s.textContent = interpolate(gettext('from %(category)s (category default: %(value)s)'), { category: c.label, value: c.schedulingLabel }, true);
    const p = $('[data-from-public]'); if (p) p.textContent = interpolate(c.public
      ? gettext('from %(category)s (category default: public)')
      : gettext('from %(category)s (category default: not public)'), { category: c.label }, true);
  }
  function presetFromCategory() {
    const c = CAT[kindValue()];
    if (!c) return;
    if (publicBox && !touched.public) publicBox.checked = !!c.public;
    if (tree && !touched.audience && window.RCJAudienceTree) window.RCJAudienceTree.set(tree, c.who);
  }
  if (publicBox) publicBox.addEventListener('change', () => { touched.public = true; });
  if (tree) tree.addEventListener('change', (e) => { if (e.isTrusted) touched.audience = true; });
  form.addEventListener('change', (e) => { if (e.target && e.target.name === 'categories') { fromLines(); presetFromCategory(); } });
  fromLines();

  // Picking an event category preselects its default Scheduling (the user may change it).
  const kindEl = document.querySelector('[data-scheduling-defaults]');
  const schedBoxes = document.querySelectorAll('input[name="scheduling"]');
  if (kindEl && schedBoxes.length) {
    let defaults = {};
    try { defaults = JSON.parse(kindEl.getAttribute('data-scheduling-defaults') || '{}'); } catch (e) { defaults = null; }
    if (defaults) {
      const list = schedBoxes[0].closest('[data-picklist]');
      document.addEventListener('change', (e) => {
        if (!e.target || e.target.name !== 'categories') return;
        const first = document.querySelector('input[name="categories"]:checked');
        const want = defaults[first ? first.value : ''] || '';
        schedBoxes.forEach((b) => { b.checked = b.value === want; });
        if (list && list.picklist) list.picklist.refresh();
      });
    }
  }
})();
