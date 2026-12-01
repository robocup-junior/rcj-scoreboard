// Execute shipped tournament_create.js against a bounded DOM double; no browser/layout claim.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const src = fs.readFileSync(path.resolve(__dirname, '../../../static/js/tournament_create.js'), 'utf8');

function radioList(name, values, checked) {
  const container = {prepend(...rows) { this.rows = [...rows, ...this.rows.filter(r => !rows.includes(r))]; }};
  container.rows = values.map(value => {
    const input = {name, value, checked: value === checked, refreshed: 0};
    const row = {parentElement: container, querySelector: () => input, input};
    input.closest = sel => sel === '[data-picklist]' ? root : row;
    return row;
  });
  const root = {picklist: {refresh() { root.refreshes++; }}, refreshes: 0};
  return {container, root, inputs: container.rows.map(r => r.input)};
}

function run({zone, regions, timezones, checkedZone = '', aliases, regionTimezones}) {
  const region = radioList('region', ['', ...regions], '');
  const tz = radioList('timezone', timezones, checkedZone);
  const json = {'timezone-aliases': aliases, 'region-timezones': regionTimezones};
  const all = [...region.inputs, ...tz.inputs];
  const document = {
    querySelector: () => null,
    getElementById: id => (json[id] === undefined ? null : {textContent: JSON.stringify(json[id])}),
    querySelectorAll: sel => {
      const m = /name="(\w+)"/.exec(sel);
      return sel.startsWith('input[type=radio]') && m ? all.filter(i => i.name === m[1]) : [];
    },
  };
  const Intl = {DateTimeFormat: () => ({resolvedOptions: () => ({timeZone: zone})})};
  vm.runInNewContext(src, {document, Intl, JSON});
  return {
    checkedZone: tz.inputs.filter(i => i.checked).map(i => i.value),
    regionOrder: region.container.rows.map(r => r.input.value),
    zoneListRefreshed: tz.root.refreshes > 0,
    regionListRefreshed: region.root.refreshes > 0,
  };
}

const regions = ['a', 'b', 'c'];
const regionTimezones = {'Europe/Berlin': ['c']};
const result = {
  fresh: run({zone: 'Europe/Berlin', regions, timezones: ['Europe/Berlin', 'Asia/Kolkata'], aliases: {}, regionTimezones}),
  legacy: run({zone: 'Asia/Calcutta', regions, timezones: ['Europe/Berlin', 'Asia/Kolkata'], aliases: {'Asia/Calcutta': 'Asia/Kolkata'}, regionTimezones}),
  rerender: run({zone: 'Asia/Kolkata', regions, timezones: ['Europe/Berlin', 'Asia/Kolkata'], checkedZone: 'Europe/Berlin', regionTimezones}),
};
console.log(JSON.stringify(result));
