// The Ranking pages: every settings card saves itself as you change it (a form marked
// [data-rank-form]; the plain Save button inside <noscript> is the fallback).
//
// - A form with weights (input.rank-weight) must add up to 100%, the rule the server holds too:
//   until then a pill says so and nothing is sent.
// - Numbers save 500 ms after the last keystroke and at once on change (blur, Enter); selects and
//   checkboxes save at once.
// - [data-weighted-only] parts of a form show only while its mode choice is on "weighted".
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

  function cents(text) {
    var value = parseFloat(String(text).trim().replace(",", "."));
    return isFinite(value) && value >= 0 && value <= 100 ? Math.round(value * 100) : null;
  }

  function weightsOf(form) {
    return Array.prototype.slice.call(form.querySelectorAll("input.rank-weight")).filter(function (input) {
      return !input.closest("[hidden]");
    });
  }

  function show(form, text, ok) {
    var pill = form.querySelector("[data-weights-sum]");
    if (!pill) { return; }
    pill.textContent = text;
    pill.classList.toggle("ok", ok);
    pill.classList.toggle("warn", !ok);
  }

  function toggleWeighted(form) {
    var mode = form.querySelector("input[name=mode]:checked");
    if (!mode) { return; }
    form.querySelectorAll("[data-weighted-only]").forEach(function (part) {
      part.hidden = mode.value !== "weighted";
    });
  }

  // Which card a form is, the same across a redraw: what it saves, and for which league or stage.
  function cardKey(form) {
    return ["action", "league", "stage"].map(function (name) {
      var input = form.elements[name];
      return input ? input.value : "";
    }).join(":");
  }

  // Redraw the page so the tables show the saved numbers. A card refused as stale keeps its
  // draft: the redrawn copy of that card is replaced by the one on screen.
  function refresh() {
    var bar = document.querySelector("form[data-saved-filter]");
    if (!bar || !bar.requestSubmit) { return; }
    var kept = Array.prototype.slice.call(root.querySelectorAll("form[data-rank-stale]"));
    if (kept.length) {
      document.addEventListener("content:swapped", function put(event) {
        document.removeEventListener("content:swapped", put);
        var fresh = event.detail.root.querySelectorAll("form[data-rank-form]");
        kept.forEach(function (form) {
          var key = cardKey(form);
          Array.prototype.forEach.call(fresh, function (twin) {
            if (cardKey(twin) === key) { twin.replaceWith(form); }
          });
        });
      });
    }
    bar.requestSubmit();
  }

  // The Documents form in "Sum of points" mode has no weights, so no "Weights: 100%" message.
  function sumMode(form) {
    var mode = form.querySelector("input[name=mode]:checked");
    return !!mode && mode.value === "sum";
  }

  function serialize(form) {
    return Array.from(new FormData(form).entries())
      .map(function (pair) { return pair[0] + "=" + pair[1]; })
      .join("&");
  }

  function save(form) {
    window.clearTimeout(timers.get(form));
    timers.delete(form);
    var inputs = weightsOf(form);
    var values = inputs.map(function (input) { return cents(input.value); });
    if (values.some(function (v) { return v === null; })) {
      show(form, "Give every part a weight between 0 and 100%.", false);
      return;
    }
    if (inputs.length) {
      var total = values.reduce(function (a, b) { return a + b; }, 0);
      if (Math.abs(total - 10000) > 1) {
        show(form, "Weights add up to " + total / 100 + "%, must be 100%.", false);
        return;
      }
    }
    // A second save needs the token returned by the first one. A Django form with a prefix
    // names its token "<prefix>-token".
    var token = !!form.querySelector('input[name="token"], input[name$="-token"]');
    if (token && latest.has(form)) { return; }
    var body = new FormData(form);
    var key = serialize(form);
    if (key === sent.get(form)) {
      if (inputs.length && !sumMode(form)) { show(form, "Weights: " + total / 100 + "% \u2713", true); }
      return;
    }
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
        if (token) { latest.delete(form); }
        if (result.ok) {
          var tokens = result.data.tokens;
          if (tokens) {
            var edited = serialize(form) !== key;
            Object.keys(tokens).forEach(function (name) {
              if (form.elements[name]) { form.elements[name].value = tokens[name]; }
            });
            // Keep the newer input in place until its own save succeeds.
            if (edited) {
              if (!timers.has(form)) { save(form); }
              return;
            }
            key = serialize(form);
          }
          sent.set(form, key);
          if (!sumMode(form)) { show(form, result.data.text, true); }
          toast(result.data.message || "Saved", "success");
          refresh();
        } else {
          if (result.data.stale) {
            form.setAttribute("data-rank-stale", "");
            var link = document.createElement("a");
            link.href = window.location.href;
            link.target = "_blank";
            link.rel = "noopener";
            link.textContent = "Open latest version in a new tab";
            form.append(result.data.error + " ", link);
            form.querySelector("fieldset").disabled = true;
          }
          show(form, result.data.error || "Not saved.", false);
          toast(result.data.error || "Could not save.", "error");
        }
      })
      .catch(function () {
        if (token) { latest.delete(form); }
        toast("Could not save.", "error");
      });
  }

  function formOf(event) {
    var form = event.target && event.target.form;
    return form && form.matches("form[data-rank-form]") ? form : null;
  }

  root.querySelectorAll("form[data-rank-form]").forEach(function (form) {
    toggleWeighted(form);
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
    toggleWeighted(form);
    save(form);
  });
  root.addEventListener("submit", function (event) {
    var form = formOf(event);
    if (!form) { return; }
    event.preventDefault();
    save(form);
  });
})();
