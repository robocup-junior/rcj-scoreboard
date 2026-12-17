// The Ranking pages: every settings card saves itself as you change it (a form marked
// [data-rank-form]; the plain Save button inside <noscript> is the fallback).
//
// - Numbers save 500 ms after the last keystroke and at once on change (blur, Enter); selects and
//   checkboxes save at once.
// - After a save the page is refreshed in place through the filter bar, so the tables show the
//   new numbers.
// Bound on the page's own root, so the listeners go with the page when tab_swap.js swaps it out;
// the root is marked so a re-run of this script cannot double them.
(function () {
  "use strict";

  var root = document.querySelector("[data-swap-root]") || document.body;
  if (root.hasAttribute("data-rank-bound")) { return; }
  root.setAttribute("data-rank-bound", "");

  var DEBOUNCE_MS = 500;
  var timers = new Map();
  var latest = new Map();
  var sent = new Map();

  function toast(message, level) {
    if (window.rcj && window.rcj.toast) { window.rcj.toast(message, { level: level }); }
  }

  function refresh() {
    var bar = document.querySelector("form[data-saved-filter]");
    if (bar && bar.requestSubmit) { bar.requestSubmit(); }
  }

  function serialize(form) {
    return Array.from(new FormData(form).entries())
      .map(function (pair) { return pair[0] + "=" + pair[1]; })
      .join("&");
  }

  function save(form) {
    window.clearTimeout(timers.get(form));
    timers.delete(form);
    var body = new FormData(form);
    var key = serialize(form);
    if (key === sent.get(form)) { return; }
    var seq = (latest.get(form) || 0) + 1;
    latest.set(form, seq);
    fetch(form.getAttribute("action") || window.location.href, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { Accept: "application/json", "X-CSRFToken": window.rcj.csrf(), "X-Requested-With": "fetch" },
    })
      .then(function (response) {
        return response.json().then(
          function (data) { return { ok: response.ok, data: data }; },
          function () { return { ok: false, data: {} }; }
        );
      })
      .then(function (result) {
        if (latest.get(form) !== seq) { return; }
        if (result.ok) {
          sent.set(form, key);
          toast(result.data.message || "Saved", "success");
          refresh();
        } else {
          toast(result.data.error || "Could not save.", "error");
        }
      })
      .catch(function () { toast("Could not save.", "error"); });
  }

  function formOf(event) {
    var form = event.target && event.target.form;
    return form && form.matches("form[data-rank-form]") ? form : null;
  }

  root.querySelectorAll("form[data-rank-form]").forEach(function (form) {
    sent.set(form, serialize(form));
  });

  root.addEventListener("input", function (event) {
    var form = formOf(event);
    if (!form || event.target.type !== "number") { return; }
    window.clearTimeout(timers.get(form));
    timers.set(form, window.setTimeout(function () { save(form); }, DEBOUNCE_MS));
  });
  root.addEventListener("change", function (event) {
    var form = formOf(event);
    if (!form) { return; }
    save(form);
  });
  root.addEventListener("submit", function (event) {
    var form = formOf(event);
    if (!form) { return; }
    event.preventDefault();
    save(form);
  });
})();
