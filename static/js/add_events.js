/* The Add events screen (P-C16): the form places events, the one calendar below draws them as a
 * proposed layer, the user drags and resizes them, and "Add events" sends them back as
 * items_json. Placing is done by the server (core/event_plan.py): one request per change. */
(function () {
  const form = document.getElementById('add-events-form');
  if (!form) return;
  const $ = (s, r) => (r || form).querySelector(s), $$ = (s, r) => [...(r || form).querySelectorAll(s)];
  const field = (n) => form.elements.namedItem(n); // "length" must not read the collection's length.
  const edit = form.dataset.edit === '1', excludeEvent = form.dataset.excludeEvent || '';
  const val = (n) => (field(n) ? field(n).value : '');
  const out = field('items_json');
  const CSRF = form.querySelector('[name=csrfmiddlewaretoken]').value;
  let timer = 0, seq = 0, skip = new Set();
  const day0 = form.dataset.prefillDay || '', start0 = form.dataset.prefillStart || '';
  let useDrag = !!(day0 && start0); // a drag on a table: the first placement is exactly there

  const vals = (n) => { const f = field(n); if (!f) return []; if (f.length && !f.tagName) return [...f].filter((x) => x.checked).map((x) => x.value); return [...f.options || []].filter((o) => o.selected).map((o) => o.value); };
  const checked = (n) => [...form.querySelectorAll('[name="' + n + '"]')].filter((x) => x.checked).map((x) => x.value);
  const audienceValues = () => [...new Set([...form.querySelectorAll('[data-audience-tree] input[type="checkbox"][name="audience"]')].filter((x) => x.checked).map((x) => x.value)
    .concat([...form.querySelectorAll('input[data-aud-contact]')].filter((x) => !x.disabled).map((x) => x.value)))];
  // The event categories are a pick list of checkboxes; the first ticked one gives the defaults.
  const kindValue = () => checked('categories')[0] || '';
  const mode = () => (checked('when')[0] || 'once');
  function body() {
    const b = { mode: mode(), name: field('name').value, kind: kindValue(), categories: checked('categories'), length: val('length'), instances: val('instances'),
      tables: vals('tables'), audience: audienceValues(),
      skip: [...skip], scheduling: checked('scheduling')[0] || '' };
    if (useDrag) { b.day = day0; b.start = start0; }
    if (edit && excludeEvent) b.exclude_event = +excludeEvent;
    return b;
  }
  async function post(url, payload) {
    const r = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF, Accept: 'application/json' }, body: JSON.stringify(payload) });
    let j = {}; try { j = await r.json(); } catch (e) { j = { error: 'The server answered ' + r.status + '.' }; }
    return { status: r.status, json: j };
  }
  const cal = () => window.RCJCalendar;
  function show(items) {
    const proposed = items.map((i, n) => ({ id: -(n + 1), name: i.name, day: i.day, start: i.s, end: i.e, tables: i.tables, level: i.level, reasons: i.reasons, team: i.team }));
    cal().setProposed(proposed);
    out.value = JSON.stringify(items.map((i) => ({ start: i.start, end: i.end, tables: i.tables, team: i.team, name: i.name })));
    const w = $('[data-proposed-warnings]', document), ul = $('ul', w), bad = items.filter((i) => i.level !== 'ok');
    ul.replaceChildren();
    for (const i of bad) for (const r of i.reasons) { const li = document.createElement('li'); li.textContent = i.name + ': ' + r; ul.append(li); }
    const n = bad.reduce((a, i) => a + i.reasons.length, 0);
    w.hidden = !n; $('[data-proposed-count]', w).textContent = n + ' warning' + (n === 1 ? '' : 's') + ' ';
    const placed = $('[data-place-status]'); if (placed) placed.textContent = items.length ? items.length + ' calendar item' + (items.length === 1 ? '' : 's') + ' scheduled' : '';
    if (items[0]) cal().showDay(items[0].day);
    const line = $('[data-edit-line]', document);
    if (line && items[0]) line.textContent = editLine(items[0]);
  }
  const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const hhmm = (m) => String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  function editLine(i) {
    const d = new Date(i.day + 'T12:00:00');
    return WEEKDAYS[d.getDay()] + ' ' + d.getDate() + ' ' + MONTHS[d.getMonth()] + ' ' + hhmm(i.s) + '–' + hhmm(i.e) + ' · drag or resize it on the calendar';
  }
  function fromCalendar() { // the user dragged or resized something
    return cal().proposed().map((p) => ({ name: p.name, start: p.day + 'T' + hh(p.start), end: p.day + 'T' + hh(p.end), tables: p.tables, team: p.team || null }));
  }
  const hh = (m) => String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  async function place() {
    const my = ++seq, status = $('[data-place-status]'); status.textContent = 'Placing…';
    const r = await post(form.dataset.planUrl, body());
    if (my !== seq) return;
    if (r.status !== 200) { status.textContent = r.json.error || 'Could not schedule the calendar items.'; return; }
    renderTeams(r.json.teams); show(r.json.items); useDrag = false;
  }
  async function reprobe() {
    const items = fromCalendar(), my = ++seq;
    const r = await post(form.dataset.probeUrl, Object.assign(body(), { items }));
    if (my !== seq || r.status !== 200) return;
    show(r.json.items);
  }
  function renderTeams(teams) {
    const box = $('[data-slot-teams]'), list = $('[data-slot-list]');
    if (!box) return;
    box.hidden = mode() !== 'per_team';
    list.replaceChildren();
    if (!teams || !teams.length) { $('[data-slot-count]').textContent = ''; return; }
    for (const t of teams) {
      const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = !skip.has(t.id); cb.dataset.slotTeam = t.id;
      cb.addEventListener('change', () => { cb.checked ? skip.delete(t.id) : skip.add(t.id); field('skip_teams').value = [...skip].join(','); schedule(); });
      const l = document.createElement('label'); l.className = 'small'; l.append(cb, ' ' + t.league + ' · ' + t.name); list.append(l);
    }
    const n = teams.length - skip.size;
    $('[data-slot-count]').textContent = n + ' team' + (n === 1 ? '' : 's') + ' → ' + n + ' slot' + (n === 1 ? '' : 's') + '.';
  }
  const schedule = () => { clearTimeout(timer); timer = setTimeout(edit ? reprobe : place, 400); };
  function syncMode() {
    const m = mode();
    for (const el of $$('[data-when-field="instances"]')) el.hidden = m !== 'multiple';
    const teams = $('[data-slot-teams]'); if (teams) teams.hidden = m !== 'per_team';
  }
  for (const n of ['name', 'length', 'instances']) if (field(n)) field(n).addEventListener('input', () => { syncMode(); schedule(); });
  form.addEventListener('change', (e) => { if (e.target && e.target.name === 'categories') { syncMode(); schedule(); } });
  for (const n of ['when', 'scheduling']) $$('[name="' + n + '"]').forEach((e) => e.addEventListener('change', () => { syncMode(); schedule(); }));
  form.addEventListener('change', (e) => {
    if (e.target && e.target.name === 'tables') {
      if (edit && cal()) cal().setProposed(cal().proposed().map((p) => ({ ...p, tables: vals('tables').map(Number) })));
      skip.clear(); schedule();
    }
  });
  const tree = $('[data-audience-tree]');
  if (tree) for (const ev of ['change', 'picklist:change']) tree.addEventListener(ev, () => { skip.clear(); schedule(); });
  const placeBtn = $('[data-place]'); if (placeBtn) placeBtn.addEventListener('click', () => { useDrag = false; place(); });
  window.addEventListener('rcj-proposed-change', reprobe);
  form.addEventListener('submit', (e) => {
    if (!out.value || out.value === '[]') { e.preventDefault(); const st = $('[data-place-status]'); if (st) st.textContent = 'Schedule the calendar items first.'; }
  });
  syncMode();
  // First paint: a server-side retry keeps its items, otherwise place from what the form says.
  if (out.value && out.value !== '[]') {
    try { const items = JSON.parse(out.value).map((i) => ({ ...i, day: i.start.slice(0, 10), s: +i.start.slice(11, 13) * 60 + +i.start.slice(14, 16), e: +i.end.slice(11, 13) * 60 + +i.end.slice(14, 16), level: 'ok', reasons: [] })); show(items); reprobe(); } catch (e) { place(); }
  } else if (!edit) place();

  /* The category presets the form (until the user picks something else): its default Scheduling
   * (event_labels.js), Public, and who it is for. The "from <category>" lines say where each
   * value came from. */
  const catNode = document.getElementById('category-info');
  let CAT = {}; try { CAT = JSON.parse(catNode ? catNode.textContent : '{}'); } catch (e) { CAT = {}; }
  let touched = { audience: edit, public: edit }; // an event being edited keeps what it has
  const publicBox = form.querySelector('input[type=checkbox][name=public]');
  function fromLines() {
    const c = CAT[kindValue()];
    if (!c) return;
    const s = $('[data-from-scheduling]'); if (s) s.textContent = 'from ' + c.label + ' (category default: ' + c.schedulingLabel + ')';
    const p = $('[data-from-public]'); if (p) p.textContent = 'from ' + c.label + ' (category default: ' + (c.public ? 'public' : 'not public') + ')';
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

  /* People (#553): the seats of the first category show (the others are off and not sent);
   * an "Add person" row lists the people holding the role it names. */
  const people = $('[data-people]');
  function syncSeats() {
    if (!people) return;
    const k = kindValue();
    for (const block of $$('[data-people-for]', people)) {
      const on = block.dataset.peopleFor === k;
      block.hidden = !on;
      for (const el of block.querySelectorAll('input, select')) el.disabled = !on;
    }
  }
  function syncRow(row) {
    const role = row.querySelector('[name="person_role"]').value, pick = row.querySelector('[name="person"]');
    for (const o of pick.options) if (o.value) o.hidden = !!role && !(o.dataset.roles || '').split(' ').includes(role);
    if (pick.selectedOptions[0] && pick.selectedOptions[0].hidden) pick.value = '';
  }
  if (people) {
    form.addEventListener('change', (e) => { if (e.target && e.target.name === 'categories') syncSeats(); });
    people.addEventListener('change', (e) => { const row = e.target.closest('[data-person-row]'); if (row && e.target.name === 'person_role') syncRow(row); });
    $$('[data-person-row]', people).forEach(syncRow);
    const add = $('[data-people-add]', people);
    if (add) add.addEventListener('click', () => {
      const rows = $$('[data-person-row]', people), copy = rows[rows.length - 1].cloneNode(true);
      for (const s of copy.querySelectorAll('select')) s.value = '';
      $('[data-people-extra]', people).append(copy); syncRow(copy);
    });
  }
})();
