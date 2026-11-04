// Select lists (#select-list): a search box above a team or region list, ticked items first,
// and an "N selected" count. Opt in with data-select-list on a <select multiple>, or on a
// wrapper of checkboxes (core.widgets.SelectListCheckboxes, or a table body / fieldset of
// checkboxes). Without this script the plain list still works. Add data-select-list-keep-order
// where rows must not jump while the host ticks them (the Advance teams table).
(function () {
  "use strict";

  function setup(list) {
    if (list.dataset.selectListReady) return;
    list.dataset.selectListReady = "1";

    var isSelect = list.tagName === "SELECT";
    var keepOrder = list.hasAttribute("data-select-list-keep-order");
    var items = isSelect
      ? Array.prototype.slice.call(list.options)
      : Array.prototype.filter.call(list.children, function (el) {
          return el.querySelector('input[type="checkbox"]');
        });
    if (!items.length) return;

    var order = new Map();
    items.forEach(function (el, i) { order.set(el, i); });

    function isChecked(el) {
      return isSelect ? el.selected : el.querySelector('input[type="checkbox"]').checked;
    }

    var tools = document.createElement("div");
    tools.className = "select-list-tools";
    var search = document.createElement("input");
    search.type = "search";
    search.className = "form-control form-control-sm select-list-search";
    search.placeholder = "Search";
    search.setAttribute("aria-label", "Search this list");
    search.setAttribute("autocomplete", "off");
    var count = document.createElement("div");
    count.className = "select-list-count form-text";
    count.setAttribute("aria-live", "polite");
    tools.appendChild(search);
    tools.appendChild(count);

    var table = list.closest("table");
    var anchor = table ? table.closest(".table-wrap") || table : list;
    anchor.parentNode.insertBefore(tools, anchor);

    function refresh() {
      var active = document.activeElement;
      var sorted = items.slice().sort(function (a, b) {
        if (keepOrder) return order.get(a) - order.get(b);
        return (isChecked(b) ? 1 : 0) - (isChecked(a) ? 1 : 0) || order.get(a) - order.get(b);
      });
      var current = isSelect
        ? Array.prototype.slice.call(list.options)
        : Array.prototype.filter.call(list.children, function (el) { return order.has(el); });
      var moved = sorted.some(function (el, i) { return el !== current[i]; });
      if (moved) {
        sorted.forEach(function (el) { list.appendChild(el); });
        // Moving a node drops keyboard focus; put it back on the same control.
        if (active && active !== document.body && list.contains(active) && document.activeElement !== active) {
          active.focus({ preventScroll: true });
        }
      }

      var query = search.value.trim().toLowerCase();
      function matches(el) {
        var text = (el.textContent || "").toLowerCase();
        return query === "" || text.indexOf(query) !== -1;
      }
      if (isSelect) {
        // Safari ignores option.hidden: rebuild the list from the options that match. A
        // selected option always stays, so it is still submitted.
        var shown = sorted.filter(function (el) { return el.selected || matches(el); });
        var now = Array.prototype.slice.call(list.options);
        if (shown.length !== now.length || shown.some(function (el, i) { return el !== now[i]; })) {
          while (list.firstChild) list.removeChild(list.firstChild);
          shown.forEach(function (el) { list.appendChild(el); });
        }
      } else {
        items.forEach(function (el) { el.hidden = !matches(el); });
      }

      var selected = items.filter(isChecked).length;
      count.textContent = selected + " selected";
    }

    search.addEventListener("input", refresh);
    list.addEventListener("change", refresh);
    refresh();
  }

  function init() {
    document.querySelectorAll("[data-select-list]").forEach(setup);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
