const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function el(attrs = {}) {
  return {attrs, hidden: false, value: '', listeners: {}, textContent: '',
    getAttribute(k) { return this.attrs[k]; },
    addEventListener(k, f) { this.listeners[k] = f; }};
}
const search = el();
search.value = 'alpha'; // the server seeded the box from ?q=alpha
const rows = [el({'data-search': 'alpha rescue'}), el({'data-search': 'beta rescue'})];
const count = el(), empty = el();
const ids = {'filter-q': search, 'team-filter-count': count, 'team-filter-empty': empty};
global.document = {getElementById: id => ids[id], querySelector: () => count, querySelectorAll: () => rows};
for (const name of ['i18n', 'team_access_filter']) vm.runInThisContext(fs.readFileSync(path.resolve(__dirname, `../../../static/js/${name}.js`), 'utf8'));
const initial = rows.map(row => row.hidden);
const initialCount = count.textContent;
search.value = '';
search.listeners.input();
console.log(JSON.stringify({initial, widened: rows.map(row => row.hidden), initialCount, count: count.textContent}));
