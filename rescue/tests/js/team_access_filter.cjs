const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function el(attrs = {}) {
  return {attrs, hidden: false, value: '', listeners: {}, textContent: '',
    getAttribute(k) { return this.attrs[k]; },
    addEventListener(k, f) { this.listeners[k] = f; }};
}
const choice = {value: 'R1', checked: true};
const league = el(); league.querySelectorAll = () => choice.checked ? [choice] : [];
const search = el();
const rows = [el({'data-league': 'R1', 'data-search': 'alpha'}), el({'data-league': 'R2', 'data-search': 'beta'})];
rows[1].hidden = true; // The server rendered R2 hidden for a direct R1 link.
const count = el(), empty = el(), submit = el();
const ids = {'filter-league': league, 'filter-q': search, 'team-filter-count': count, 'team-filter-empty': empty, 'team-filter-submit': submit};
global.document = {getElementById: id => ids[id], querySelectorAll: () => rows};
vm.runInThisContext(fs.readFileSync(path.resolve(__dirname, '../../../static/js/rescue_team_access_filter.js'), 'utf8'));
const initial = rows.map(row => row.hidden);
choice.checked = false;
league.listeners.change();
console.log(JSON.stringify({initial, widened: rows.map(row => row.hidden), count: count.textContent}));
