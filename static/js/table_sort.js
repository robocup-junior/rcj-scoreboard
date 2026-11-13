// Sortable tables: <table data-sortable id="…">. Each <th> becomes a button; a click sorts by
// that column (numbers descending first, columns with data-sort-type="text" ascending first), a
// second click flips. Cells may carry data-sort-value (raw number) so "12.50%" and pills sort
// right; otherwise the cell text is used. Ties keep server order. The choice is remembered in
// localStorage like cards_remember.js (page path + ?sport= + table id) and reapplied on load and
// after `content:swapped`. A <th data-sort="none"> or one holding a form control (a select-all
// checkbox) gets no button.
(function () {
  "use strict";

  function cellValue(row, col) {
    var cell = row.cells[col];
    if (!cell) return "";
    var raw = cell.getAttribute("data-sort-value");
    return raw !== null ? raw : cell.textContent.trim();
  }

  // rows: [{value, index}], kind: "number"|"text", dir: "asc"|"desc". Returns sorted copy.
  function sortRows(rows, kind, dir) {
    var sign = dir === "desc" ? -1 : 1;
    return rows.slice().sort(function (a, b) {
      var c;
      if (kind === "number") {
        var x = parseFloat(a.value), y = parseFloat(b.value);
        var xn = isNaN(x), yn = isNaN(y);
        if (xn || yn) c = xn === yn ? 0 : xn ? 1 : -1 ; // missing numbers last either way
        if (xn || yn) return c || a.index - b.index;
        c = x - y;
      } else {
        c = String(a.value).localeCompare(String(b.value), undefined, { sensitivity: "base", numeric: true });
      }
      return c * sign || a.index - b.index;
    });
  }

  function firstDir(kind) {
    return kind === "text" ? "asc" : "desc";
  }

  function nextState(current, col, kind) {
    if (current && current.col === col) return { col: col, dir: current.dir === "asc" ? "desc" : "asc" };
    return { col: col, dir: firstDir(kind) };
  }

  function storageKey(table) {
    var sport = new URLSearchParams(location.search).get("sport") || "";
    return "sort:" + location.pathname + "?sport=" + sport + ":" + table.id;
  }

  function load(table) {
    try {
      var v = JSON.parse(localStorage.getItem(storageKey(table)));
      return v && typeof v.col === "number" && (v.dir === "asc" || v.dir === "desc") ? v : null;
    } catch (e) {
      return null;
    }
  }

  function save(table, state) {
    try {
      localStorage.setItem(storageKey(table), JSON.stringify(state));
    } catch (e) {
      /* storage unavailable: the sort just is not remembered */
    }
  }

  function kindOf(th) {
    return th.getAttribute("data-sort-type") === "text" ? "text" : "number";
  }

  function sortable(th) {
    return th.getAttribute("data-sort") !== "none" && !th.querySelector("input, select, textarea, button");
  }

  function render(table, state) {
    var body = table.tBodies[0];
    var heads = table.tHead.rows[0].cells;
    if (!body.rows.length) return;
    Array.prototype.forEach.call(body.rows, function (row, i) {
      if (row.dataset.sortIndex === undefined) row.dataset.sortIndex = i;
    });
    var rows = Array.prototype.map.call(body.rows, function (row) {
      return { row: row, index: +row.dataset.sortIndex, value: state ? cellValue(row, state.col) : "" };
    });
    var kind = state && heads[state.col] ? kindOf(heads[state.col]) : "number";
    var sorted = state ? sortRows(rows, kind, state.dir) : rows.slice().sort(function (a, b) { return a.index - b.index; });
    sorted.forEach(function (r) { body.appendChild(r.row); });
    Array.prototype.forEach.call(heads, function (th, i) {
      var active = state && state.col === i;
      if (active) th.setAttribute("aria-sort", state.dir === "asc" ? "ascending" : "descending");
      else th.removeAttribute("aria-sort");
      var arrow = th.querySelector(".sort-arrow");
      if (arrow) arrow.textContent = active ? (state.dir === "asc" ? "▲" : "▼") : "";
    });
  }

  function init(table) {
    if (!table.tHead || !table.tBodies[0] || !table.id) return;
    if (!table.dataset.sortReady) {
      table.dataset.sortReady = "1";
      Array.prototype.forEach.call(table.tHead.rows[0].cells, function (th, col) {
        if (!sortable(th)) return;
        var button = document.createElement("button");
        button.type = "button";
        button.className = "sort-button";
        while (th.firstChild) button.appendChild(th.firstChild);
        var arrow = document.createElement("span");
        arrow.className = "sort-arrow";
        arrow.setAttribute("aria-hidden", "true");
        button.appendChild(arrow);
        th.appendChild(button);
        button.addEventListener("click", function () {
          var state = nextState(load(table), col, kindOf(th));
          save(table, state);
          render(table, state);
        });
      });
    }
    render(table, load(table));
  }

  function apply(root) {
    (root || document).querySelectorAll("table[data-sortable]").forEach(init);
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { sortRows: sortRows, nextState: nextState, sortable: sortable };
    return;
  }

  document.addEventListener("content:swapped", function (event) {
    apply(event.detail && event.detail.root);
  });
  apply(document);
})();
