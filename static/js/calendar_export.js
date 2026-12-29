/* Print and CSV use a snapshot of the calendar already on this page. In particular a public
   calendar never asks for staff data, and an export cannot change the filters on the page. */
(() => {
  'use strict';
  const root = document.getElementById('cal-app');
  const dialog = root.querySelector('#cal2-export');
  const $ = (selector) => dialog.querySelector(selector);
  const fields = $('[data-export-choices]');
  const print = $('[data-export-print]');
  const download = $('[data-export-csv]');
  const staff = !root.dataset.readonly;
  const title = dialog.dataset.tournament;
  const node = (tag, text) => {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    return element;
  };

  // In the Team and People grids a match can be in several columns. Keep one row for it
  // with the columns that show it, and look up its physical location on the original.
  function snapshot({ data, day, view, tables, leagues, hhmm, itemState }) {
    const count = data.mode === 'count';
    // The referee count view has its own availability blocks. Never export its
    // underlying matches or events, which the people filters have not narrowed.
    const base = count ? null : data.base;
    const projected = base && view === 'calendar';
    const locations = new Map((base ? base.tables : tables).map(t => [t.id, t.name]));
    const columns = new Map();
    function include(key, ids) {
      if (!columns.has(key)) columns.set(key, new Set());
      for (const id of ids) columns.get(key).add(id);
    }
    if (projected) {
      for (const card of data.matches) include(card.copyOf, [card.table]);
      for (const e of data.events) include('event:' + e.id, e.tables);
    }

    const teams = new Map(data.teams.map(t => [t.id, t]));
    function audience(item) {
      if (!item.scope) return [item.league];
      const scope = item.scope;
      if (scope.kind === 'competition') return [];
      const ids = new Set([...scope.leagues, ...scope.teams.map(id => teams.get(id)?.league)]);
      return leagues.filter(l => ids.has(l.id) || scope.disciplines.includes(l.discipline)).map(l => l.id);
    }

    locations.set('none', gettext('No location'));
    const dates = new Set(data.days.map(d => d.date));
    const rows = [];
    function add(item, key, segments, places) {
      if (projected && !columns.has(key)) return;
      if (itemState(item) !== 'show') return;
      const where = places.length ? places.filter(id => locations.has(id)) : ['none'];
      if (!where.length) return;
      // A read-only calendar has published items only, and no referee count view.
      const publication = item.draft ? gettext('Draft') : ({ internal: gettext('Internal'), changed: gettext('Changed since published'), draft: gettext('Draft') })[item.pub];
      const status = [item.cancelled && gettext('Cancelled'), publication].filter(Boolean).join(' · ');
      const type = item.kindLabel || (item.kind === 'run' ? gettext('Run') : gettext('Match'));
      const kind = count ? gettext('Referees') : type;
      const row = {
        places: where, leagues: audience(item), columns: [...(columns.get(key) || [])], kind, status,
        title: count ? interpolate(gettext('%(name)s available'), { name: item.name }, true) : item.name || item.code || kind,
        sides: [item.home, item.away].filter(Boolean).join(' – '),
        invited: (item.scope?.teams || []).map(id => teams.get(id)).filter(Boolean),
      };
      for (const s of segments) {
        if (dates.has(s.day)) rows.push({ ...row, date: s.day, start: hhmm(s.start), end: hhmm(s.end) });
      }
    }
    // A count block holds the "Available" column; its empty ``locations`` is for the Field
    // types filter only.
    for (const e of (base || data).events) add(e, 'event:' + e.id, e.segments, count ? e.held : e.locations || e.held);
    for (const m of (base || data).matches) {
      if (m.day) add(m, m.kind + ':' + m.id, [{ ...m, end: m.start + m.dur }], m.table == null ? [] : [m.table]);
    }
    rows.sort((a, b) => a.date.localeCompare(b.date) || a.start.localeCompare(b.start));
    const used = key => new Set(rows.flatMap(r => r[key]));
    const places = used('places'), ids = used('leagues'), shown = used('columns');
    return {
      rows, day, count, tz: data.tz, days: data.days, by: data.by,
      locations: new Map([...locations].filter(([id]) => places.has(id))),
      leagues: leagues.filter(l => ids.has(l.id)),
      columns: tables.filter(t => shown.has(t.id)),
      teamGrid: projected && data.by === 'team',
    };
  }

  // Each choice list is the shared pick list. Fill its rows at open time, after the
  // read-only calendar has loaded, using only the values in this filtered snapshot.
  function choices(key, label, pairs, selected = () => true) {
    if (!pairs.length) return;
    const wrap = node('div');
    wrap.dataset.choices = key;
    wrap.append($('[data-export-picker]').content.cloneNode(true));
    wrap.querySelector('.form-label').textContent = label;
    const list = wrap.querySelector('[data-pl-scroll]');
    for (const [id, text] of pairs) {
      const row = node('div'), input = node('input'), name = node('label', text);
      row.className = 'form-check pl-row';
      row.dataset.plRow = '';
      input.type = 'checkbox';
      input.className = 'form-check-input';
      input.name = 'export-' + key;
      input.id = input.name + '-' + id;
      input.value = id;
      input.checked = selected(id);
      name.className = 'form-check-label';
      name.htmlFor = input.id;
      row.append(input, name);
      list.append(row);
    }
    fields.append(wrap);
  }

  let source, picked;
  function refresh() {
    const selected = key => new Set([...fields.querySelectorAll('input[name="export-' + key + '"]:checked')].map(i => i.value));
    const days = selected('days'), locations = selected('locations');
    const leagues = selected('leagues'), columns = selected('columns');
    const selectedTeams = new Map(source.columns.filter(t => columns.has(t.id)).map(t => [t.id, t.leagues[0]]));
    picked = [];
    for (const row of source.rows) {
      if (!days.has(row.date)) continue;
      const places = row.places.filter(id => locations.has(String(id)));
      const cols = row.columns.filter(id => columns.has(id));
      if (!places.length || (row.columns.length && !cols.length)) continue;
      // A briefing can invite one league and a named team from a different league.
      // In Team view both choices must match the same column.
      const ids = source.teamGrid && cols.length ? cols.map(id => selectedTeams.get(id)) : row.leagues;
      const names = source.leagues.filter(l => ids.includes(l.id) && leagues.has(String(l.id)));
      if (row.leagues.length && !names.length) continue;
      const invited = row.invited.filter(team => names.some(l => l.id === team.league)
        && (!source.teamGrid || columns.has('team:' + team.id)));
      const teams = row.sides || invited.map(t => t.name).join(', ');
      picked.push({ ...row, places, teams, league: row.leagues.length ? names.map(l => l.abbrev).join(', ') : '' });
    }
    print.disabled = download.disabled = !picked.length;
    $('[data-export-count]').textContent = picked.length
      ? interpolate(ngettext('%(n)s scheduled item', '%(n)s scheduled items', picked.length), { n: picked.length }, true) + ' · ' + source.tz
      : gettext('No scheduled items match this selection.');
  }

  root.querySelector('[data-export-open]').addEventListener('click', () => {
    source = snapshot(window.RCJCalendar.exportView());
    fields.replaceChildren();
    choices('days', gettext('Days'), source.days.map(d => [d.date, d.full]), id => source.day === 'tour' || source.day === id);
    const places = gettext('Fields and rooms');
    choices('locations', source.count ? gettext('Column') : places, [...source.locations]);
    choices('leagues', gettext('Leagues'), source.leagues.map(l => [l.id, l.name + ' (' + l.abbrev + ')']));
    choices('columns', source.by === 'team' ? gettext('Teams') : gettext('People'), source.columns.map(t => [t.id, t.name]));
    window.RCJPickList.init(fields);
    refresh();
    dialog.showModal();
  });
  fields.addEventListener('picklist:change', refresh);
  $('[data-export-close]').addEventListener('click', () => dialog.close());

  const where = row => row.places.map(id => source.locations.get(id)).join(', ');
  function cell(text) {
    // Match core.csv_safe for spreadsheet formula prefixes, then escape quotes and commas.
    text = String(text ?? '');
    const safe = /^[=+@\t\r-]/.test(text) ? "'" + text : text;
    return '"' + safe.replaceAll('"', '""') + '"';
  }
  download.addEventListener('click', () => {
    // The column names stay the same in every language, for whatever reads the file.
    const rows = [['Date', 'Start', 'End', 'Time zone', 'Location', 'League', 'Type', 'Item', 'Teams', 'Status']]; // not translated
    for (const r of picked) rows.push([r.date, r.start, r.end, source.tz, where(r), r.league, r.kind, r.title, r.teams, r.status]);
    const csv = rows.map(row => row.map(cell).join(',') + '\r\n');
    const link = node('a');
    link.href = URL.createObjectURL(new Blob(['\uFEFF', ...csv], { type: 'text/csv;charset=utf-8' }));
    link.download = 'calendar.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });

  function sheet(group, rows, perLocation) {
    const section = node('section'), table = node('table');
    const header = table.createTHead();
    const calendar = staff ? gettext('Staff calendar') : gettext('Calendar');
    const heading = node('th', [title, calendar, source.tz].join(' · '));
    heading.colSpan = 4;
    const name = node('div', group);
    name.className = 'cal2-paper-title';
    heading.append(name);
    header.insertRow().append(heading);
    const labels = header.insertRow();
    for (const text of [gettext('Time'), perLocation ? gettext('Date') : gettext('Location'), gettext('League'), pgettext('calendar', 'Item')]) labels.append(node('th', text));
    const body = table.createTBody();
    for (const row of rows) {
      const info = node('td');
      info.append(node('strong', row.title));
      if (row.teams) info.append(node('div', row.teams));
      if (row.status) info.append(node('div', row.status));
      body.insertRow().append(node('td', row.start + '–' + row.end),
        node('td', perLocation ? row.date : where(row)), node('td', row.league), info);
    }
    section.append(table);
    return section;
  }

  print.addEventListener('click', () => {
    const perLocation = $('[data-export-group] input:checked').value === 'location';
    const paper = node('div');
    paper.id = 'cal2-paper';
    const groups = perLocation ? source.locations : source.days.map(d => [d.date, d.full + ' ' + d.date.slice(0, 4)]);
    for (const [id, name] of groups) {
      const rows = picked.filter(r => perLocation ? r.places.includes(id) : r.date === id);
      if (rows.length) paper.append(sheet(name, rows, perLocation));
    }
    dialog.close();
    document.body.append(paper);
    window.addEventListener('afterprint', () => paper.remove(), { once: true });
    window.print();
  });
})();
