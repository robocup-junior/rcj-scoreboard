// The Items tab of the materials area: rows save themselves when their select or date changes,
// the tick column counts for the deadline bar, and the bar's shortcuts fill its date, time and zone.
(function () {
  "use strict";

  document.querySelectorAll("form[data-doc-inline]").forEach(function (form) {
    form.addEventListener("change", function () { form.requestSubmit(); });
    form.querySelectorAll("[data-inline-fallback]").forEach(function (b) { b.hidden = true; });
  });

  // League weights save as you type: 500 ms after the last keystroke, and at once on change
  // (blur, Enter). They must add up to 100%, the rule the server holds too; until then the pill
  // says so and nothing is sent. Bound on the page's own root, so the listeners go with the page
  // when tab_swap.js swaps it out; the root is marked so a re-run of this script cannot double
  // them.
  var firstWeight = document.querySelector("input.doc-weight");
  var weightRoot = firstWeight && (firstWeight.closest("[data-swap-root]") || document.body);
  if (weightRoot && !weightRoot.hasAttribute("data-weights-bound")) {
    weightRoot.setAttribute("data-weights-bound", "");
    var DEBOUNCE_MS = 500;
    var timers = new Map();
    var sent = new Map();
    var latest = new Map();
    var toast = function (message, level) {
      if (window.rcjToast) { window.rcjToast(message, { level: level }); }
    };
    var cents = function (text) {
      var value = parseFloat(String(text).trim().replace(",", "."));
      return isFinite(value) && value >= 0 && value <= 100 ? Math.round(value * 100) : null;
    };
    var inputsOf = function (form) {
      return Array.prototype.slice.call(document.querySelectorAll("input.doc-weight")).filter(function (i) {
        return i.form === form;
      });
    };
    var show = function (form, text, ok) {
      var pill = form.querySelector("[data-weights-sum]");
      if (!pill) { return; }
      pill.textContent = text;
      pill.classList.toggle("ok", ok);
      pill.classList.toggle("warn", !ok);
    };
    var save = function (form) {
      window.clearTimeout(timers.get(form));
      timers.delete(form);
      var values = inputsOf(form).map(function (i) { return cents(i.value); });
      if (values.some(function (v) { return v === null; })) {
        show(form, "Give every document a weight between 0 and 100%.", false);
        return;
      }
      var total = values.reduce(function (a, b) { return a + b; }, 0);
      if (total !== 10000) {
        show(form, "Weights add up to " + total / 100 + "%, must be 100%.", false);
        return;
      }
      var key = values.join(",");
      // What the page was served with, until a save says otherwise.
      if (!sent.has(form)) {
        sent.set(form, inputsOf(form).map(function (i) { return cents(i.defaultValue); }).join(","));
      }
      if (key === sent.get(form)) {
        show(form, "Weights: " + total / 100 + "% \u2713", true);
        return;
      }
      var seq = (latest.get(form) || 0) + 1;
      latest.set(form, seq);
      var token = form.querySelector('input[name="csrfmiddlewaretoken"]');
      fetch(form.getAttribute("action") || window.location.href, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        headers: { Accept: "application/json", "X-CSRFToken": token ? token.value : "", "X-Requested-With": "fetch" },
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
            show(form, result.data.text, true);
            toast(result.data.message || "Weights saved", "success");
          } else {
            show(form, result.data.error || "The weights were not saved.", false);
            toast(result.data.error || "The weights could not be saved.", "error");
          }
        })
        .catch(function () { toast("The weights could not be saved.", "error"); });
    };
    var weightInput = function (event) {
      var t = event.target;
      return t && t.matches && t.matches("input.doc-weight") && t.form ? t : null;
    };
    weightRoot.addEventListener("input", function (event) {
      var t = weightInput(event);
      if (!t) { return; }
      window.clearTimeout(timers.get(t.form));
      timers.set(t.form, window.setTimeout(function () { save(t.form); }, DEBOUNCE_MS));
    });
    weightRoot.addEventListener("change", function (event) {
      var t = weightInput(event);
      if (t) { save(t.form); }
    });
    weightRoot.addEventListener("submit", function (event) {
      if (event.target.matches && event.target.matches("form[data-weights-form]")) {
        event.preventDefault();
        save(event.target);
      }
    });
  }

  var bar = document.getElementById("deadline-bar");
  if (!bar) { return; }
  var ticks = function () { return document.querySelectorAll('input[name="items"][form="deadline-bar"]'); };
  var button = bar.querySelector("[data-apply]");
  var count = function () {
    var n = 0;
    ticks().forEach(function (box) { if (box.checked) { n += 1; } });
    return n;
  };
  var refresh = function () {
    var n = count();
    button.textContent = "Set on the ticked rows (" + n + ")";
    button.disabled = n === 0;
  };
  // On the page's own root, so the listener goes with the page when tab_swap.js swaps it out.
  (bar.closest("[data-swap-root]") || document).addEventListener("change", function (event) {
    var t = event.target;
    if (t.matches('input[name="items"][form="deadline-bar"]')) { refresh(); }
    if (t.matches("[data-tick-all]")) {
      document.querySelectorAll('input[name="items"][data-league="' + t.dataset.tickAll + '"]').forEach(function (box) {
        box.checked = t.checked;
      });
      refresh();
    }
  });
  bar.querySelectorAll("[data-shortcut]").forEach(function (b) {
    b.addEventListener("click", function () {
      var parts = b.dataset.value.split("T");
      bar.querySelector('[name="date"]').value = parts[0];
      bar.querySelector('[name="time"]').value = parts[1];
      bar.querySelector('[name="zone"]').value = b.dataset.zone;
    });
  });
  refresh();
})();
