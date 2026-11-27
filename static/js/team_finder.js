// "Find your team" on the tournament page: turns the plain team <select> into a type-to-search
// box. Focusing it lists every team, typing filters, a click or arrows + Enter fill the box with
// the team; the → button (or Enter on a filled box) opens it. Without JavaScript the select and the → button keep working (GET ?team=<pk>).
(function () {
  'use strict';

  function norm(text) {
    return text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  }

  function enhance(form) {
    var select = form.querySelector('select[name="team"]');
    if (!select) return;
    var teams = Array.prototype.filter.call(select.options, function (o) { return o.value; })
      .map(function (o) { return { pk: o.value, label: o.textContent, key: norm(o.textContent) }; });
    var listId = select.id + '-results';

    var box = document.createElement('div');
    box.className = 'team-finder-box';
    var input = document.createElement('input');
    input.type = 'text';
    input.className = 'form-control';
    input.id = select.id;
    input.placeholder = 'Type or pick a team';
    input.autocomplete = 'off';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-controls', listId);
    var list = document.createElement('ul');
    list.className = 'team-finder-results';
    list.id = listId;
    list.setAttribute('role', 'listbox');
    list.hidden = true;
    box.appendChild(input);
    box.appendChild(list);

    select.removeAttribute('id');
    select.hidden = true;
    select.required = false;
    select.parentNode.insertBefore(box, select);

    var active = -1;
    var shown = [];

    function choose(team) {
      select.value = team.pk;
      input.value = team.label;
      close();
    }

    function go(team) {
      choose(team);
      form.submit();
    }

    function close() {
      list.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    }

    function mark(index) {
      var items = list.children;
      if (active >= 0 && items[active]) items[active].removeAttribute('aria-selected');
      active = index;
      if (active >= 0 && items[active]) {
        items[active].setAttribute('aria-selected', 'true');
        input.setAttribute('aria-activedescendant', items[active].id);
        items[active].scrollIntoView({ block: 'nearest' });
      }
    }

    function render() {
      var words = norm(input.value).split(/\s+/).filter(Boolean);
      shown = teams.filter(function (t) {
        return words.every(function (w) { return t.key.indexOf(w) !== -1; });
      });
      list.textContent = '';
      shown.forEach(function (team, i) {
        var li = document.createElement('li');
        li.id = listId + '-' + i;
        li.setAttribute('role', 'option');
        var parts = team.label.split(' · ');
        var name = document.createElement('span');
        name.className = 'team-finder-name';
        name.textContent = parts[0];
        li.appendChild(name);
        if (parts[1]) {
          var league = document.createElement('span');
          league.className = 'team-finder-league';
          league.textContent = parts.slice(1).join(' · ');
          li.appendChild(league);
        }
        li.addEventListener('mousedown', function (e) { e.preventDefault(); choose(team); });
        list.appendChild(li);
      });
      if (!shown.length) {
        var none = document.createElement('li');
        none.className = 'team-finder-none';
        none.textContent = 'No team matches';
        list.appendChild(none);
      }
      list.hidden = false;
      input.setAttribute('aria-expanded', 'true');
      active = -1;
      if (shown.length && words.length) mark(0);
    }

    input.addEventListener('input', function () { select.value = ''; render(); });
    input.addEventListener('focus', render);
    input.addEventListener('click', function () { if (list.hidden) render(); });
    input.addEventListener('blur', close);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        // Opening the list may already highlight the first match: keep it rather than skip it.
        var opened = list.hidden;
        if (opened) render();
        if (shown.length && !(opened && active >= 0)) mark(Math.min(active + 1, shown.length - 1));
      } else if (e.key === 'ArrowUp' && shown.length) {
        e.preventDefault();
        mark(Math.max(active - 1, 0));
      } else if (e.key === 'Enter') {
        e.preventDefault();
        if (!list.hidden && active >= 0 && shown[active]) choose(shown[active]);
        else if (select.value) form.submit();
      } else if (e.key === 'Escape') {
        close();
      }
    });
    // The → button: open the chosen team, else the highlighted or only match, else show the list.
    form.addEventListener('submit', function (e) {
      if (select.value) return;
      e.preventDefault();
      var pick = shown[active] || (shown.length === 1 && shown[0]);
      if (pick && input.value.trim()) go(pick);
      else input.focus();
    });
  }

  document.querySelectorAll('form[data-team-finder]').forEach(enhance);
})();
