/* A small month calendar to pick a tournament's first and last day by clicking (S3): click the
 * first day, then the last; the range is highlighted. The two plain date inputs stay on the
 * page and are the real fields: without this script they work as they are, and typing in them
 * moves the calendar. Any length works. */
(function () {
  var startInput = document.querySelector('input[data-date-range="start"]');
  var endInput = document.querySelector('input[data-date-range="end"]');
  if (!startInput || !endInput) return;

  // Plain text boxes, so typing a date always works and the browser's own date picker does not
  // open a second calendar next to this one. Without this script the native date inputs stay.
  [startInput, endInput].forEach(function (el) {
    el.type = 'text';
    el.setAttribute('inputmode', 'numeric');
    el.setAttribute('autocomplete', 'off');
    el.setAttribute('placeholder', gettext('YYYY-MM-DD'));
    el.setAttribute('maxlength', '10');
    // 12.03.2026 and 12/3/2026 are read as day.month.year.
    el.addEventListener('change', function () {
      var m = /^\s*(\d{1,2})[./](\d{1,2})[./](\d{4})\s*$/.exec(el.value);
      if (m) {
        el.value = m[3] + '-' + ('0' + m[2]).slice(-2) + '-' + ('0' + m[1]).slice(-2);
      }
    }, true);
  });

  var DAY = 864e5;
  var WEEKDAYS = [
    pgettext('two-letter weekday', 'Mo'), pgettext('two-letter weekday', 'Tu'),
    pgettext('two-letter weekday', 'We'), pgettext('two-letter weekday', 'Th'),
    pgettext('two-letter weekday', 'Fr'), pgettext('two-letter weekday', 'Sa'),
    pgettext('two-letter weekday', 'Su')
  ];
  var PAGE_LANGUAGE = document.documentElement.lang;
  var LOCALE = !PAGE_LANGUAGE || PAGE_LANGUAGE === 'en' ? 'en-GB' : PAGE_LANGUAGE;
  var picking = false; // the first day is chosen, the last is still to click
  var internal = false; // a change the calendar made itself

  function parse(value) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
    if (!m) return null;
    var d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return isNaN(d) ? null : d;
  }
  function iso(d) { return d.toISOString().slice(0, 10); }
  function pretty(d) {
    return d.toLocaleDateString(LOCALE, {
      weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'
    }).replace(',', '');
  }

  var first = parse(startInput.value);
  var view = first ? new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth(), 1))
                   : new Date(Date.UTC(new Date().getFullYear(), new Date().getMonth(), 1));

  var box = document.createElement('div');
  box.className = 'date-range';
  box.setAttribute('role', 'group');
  box.setAttribute('aria-label', gettext('Pick the first and the last day'));
  // The two dates may sit side by side in a .field-row: the calendar goes under the row.
  var anchor = endInput.closest('.field-row') || endInput.closest('.mb-3') || endInput.parentNode;
  anchor.parentNode.insertBefore(box, anchor.nextSibling);

  function setValues(a, b) {
    startInput.value = a ? iso(a) : '';
    endInput.value = b ? iso(b) : '';
    internal = true;
    [startInput, endInput].forEach(function (el) {
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    });
    internal = false;
  }

  function click(day) {
    var a = parse(startInput.value);
    if (!picking) {
      picking = true;
      setValues(day, null);
    } else {
      picking = false;
      if (a && day < a) setValues(day, a); else setValues(a || day, day);
    }
    render();
  }

  function shift(months) {
    view = new Date(Date.UTC(view.getUTCFullYear(), view.getUTCMonth() + months, 1));
    render();
  }

  function button(text, label, handler, key) {
    var b = document.createElement('button');
    if (key) b.setAttribute('data-key', key);
    b.type = 'button';
    b.textContent = text;
    if (label) b.setAttribute('aria-label', label);
    b.addEventListener('click', handler);
    return b;
  }

  function render() {
    // Every press rebuilds the buttons: put the keyboard focus back on the same one (V5-13).
    var focused = document.activeElement;
    var focusKey = focused && box.contains(focused) ? focused.getAttribute('data-key') : null;
    draw();
    if (focusKey) {
      var again = box.querySelector('[data-key="' + focusKey + '"]');
      if (again) again.focus();
    }
  }

  function draw() {
    var a = parse(startInput.value);
    var z = parse(endInput.value) || a;
    box.textContent = '';

    var head = document.createElement('div');
    head.className = 'date-range-head';
    var title = document.createElement('strong');
    title.textContent = view.toLocaleDateString(LOCALE, {
      month: 'long', year: 'numeric', timeZone: 'UTC'
    });
    head.appendChild(button('‹', gettext('Previous month'), function () { shift(-1); }, 'prev'));
    head.appendChild(title);
    head.appendChild(button('›', gettext('Next month'), function () { shift(1); }, 'next'));
    box.appendChild(head);

    var grid = document.createElement('div');
    grid.className = 'date-range-grid';
    WEEKDAYS.forEach(function (name) {
      var cell = document.createElement('span');
      cell.className = 'dn';
      cell.textContent = name;
      grid.appendChild(cell);
    });
    var y = view.getUTCFullYear(), mo = view.getUTCMonth();
    var offset = (new Date(Date.UTC(y, mo, 1)).getUTCDay() + 6) % 7;
    for (var i = 0; i < offset; i++) grid.appendChild(document.createElement('span'));
    var count = new Date(Date.UTC(y, mo + 1, 0)).getUTCDate();
    for (var n = 1; n <= count; n++) {
      (function (day) {
        var cls = [];
        if (a && z && day > a && day < z) cls.push('in');
        if (a && +day === +a) cls.push('s');
        if (z && +day === +z) cls.push('e');
        var cell = button(String(day.getUTCDate()), pretty(day), function () { click(day); }, 'd' + (+day));
        cell.className = cls.join(' ');
        if (cls.indexOf('s') >= 0 || cls.indexOf('e') >= 0) cell.setAttribute('aria-pressed', 'true');
        grid.appendChild(cell);
      })(new Date(Date.UTC(y, mo, n)));
    }
    box.appendChild(grid);

    var info = document.createElement('p');
    info.className = 'form-text mb-0';
    info.setAttribute('aria-live', 'polite');
    if (a) {
      var days = Math.round(((parse(endInput.value) || a) - a) / DAY) + 1;
      var text = picking
        ? gettext('First day %(first)s. Click the last day.')
        : days > 1
          ? ngettext('%(first)s to %(last)s (%(n)s day)', '%(first)s to %(last)s (%(n)s days)', days)
          : gettext('%(first)s (1 day)');
      info.textContent = interpolate(text, { first: pretty(a), last: pretty(z), n: days }, true);
    } else {
      info.textContent = gettext('Type the dates as YYYY-MM-DD (or DD.MM.YYYY), or click the first day, then the last day. Any length works.');
    }
    box.appendChild(info);
  }

  [startInput, endInput].forEach(function (el) {
    el.addEventListener('change', function () {
      if (internal) return;
      var a = parse(startInput.value);
      if (a) view = new Date(Date.UTC(a.getUTCFullYear(), a.getUTCMonth(), 1));
      picking = false;
      render();
    });
  });
  render();
})();
