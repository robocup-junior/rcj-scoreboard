// Results-entry grid: per-row JSON submit, a saved row stays in its slot (and
// stays listed until reload), a live "N of M left to score" counter and
// Enter-moves-to-next-row. The handlers are delegated on `document`, so they
// also drive rows inside the Ctrl+K match popup (kbar.js). Text from JSON
// responses and the DOM only ever goes through textContent and every href
// passes through safeUrl(). The one HTML insertion is the popup's row fragment
// (kbar.js): same-origin, text/html only, rendered and escaped by Django.
(function () {
  "use strict";

  function getCookie(name) {
    var m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function setStatus(row, nodes) {
    var cell = row.querySelector(".mre-status");
    if (!cell) return;
    cell.replaceChildren.apply(cell, nodes);
  }

  function setStatusError(row, message) {
    setStatus(row, [el("div", "mre-error", message)]);
  }

  // Same-origin paths or http(s) only: no javascript:, data: or scheme-relative "//evil".
  function isSafeUrl(value) {
    if (typeof value !== "string" || value === "" || value.startsWith("//")) return false;
    return value.charAt(0) === "/" || /^https?:\/\//i.test(value);
  }

  function safeUrl(candidate, fallback) {
    if (isSafeUrl(candidate)) return candidate;
    return isSafeUrl(fallback) ? fallback : "#";
  }

  function lockRow(row, message, href, label) {
    row.dataset.locked = "1"; // release() must not re-enable a locked row
    row.querySelectorAll("input, button").forEach(function (node) { node.disabled = true; });
    var link = el("a", "", label);
    link.href = safeUrl(href, row.dataset.editUrl);
    setStatus(row, [document.createTextNode(message + " "), link]);
  }

  // Codes already counted, so a row can never take the counter down twice.
  var countedCodes = new Set();

  // One fewer match left to score; the pill flips to "All scored" at zero.
  function decrementRemaining(code) {
    var counter = document.getElementById("mre-remaining");
    if (!counter) return;
    if (code) {
      if (countedCodes.has(code)) return;
      countedCodes.add(code);
    }
    var total = Number(counter.dataset.total);
    var remaining = Math.max(0, Number(counter.dataset.remaining) - 1);
    counter.dataset.remaining = String(remaining);
    if (remaining > 0) {
      counter.textContent = remaining + " of " + total + " left to score";
    } else {
      counter.textContent = "All scored";
      counter.classList.remove("warn");
      counter.classList.add("ok");
    }
  }

  // Freeze a saved row in its slot: same size and position, scores kept in
  // the (now disabled) inputs, Save becomes "Saved", the "To score" label
  // reads "Scored" and the Referee-app link becomes Edit. The row stays listed.
  function markScored(row, payload) {
    row.dataset.scored = "1";
    row.classList.remove("is-unscored");
    row.classList.add("is-scored", "is-fresh");
    row.querySelectorAll("input, button").forEach(function (node) { node.disabled = true; });
    // Show what was stored, not what was typed.
    ["home_goals", "away_goals"].forEach(function (name) {
      var input = row.querySelector('[name="' + name + '"]');
      if (input && typeof payload[name] === "number") input.value = String(payload[name]);
    });
    var save = row.querySelector(".mre-save");
    if (save) save.textContent = "✓ Saved";
    var todo = row.querySelector(".mre-todo");
    if (todo) todo.textContent = "Scored";
    // The row's role="status" cell carries the warning so screen readers
    // announce it; the meta strip below is not a live region.
    setStatus(row, payload.propagation_failed
      ? [el("div", "mre-warn", "⚠ downstream propagation failed")]
      : []);

    var note = el("span", "mre-saved-note");
    var edit = el("a", "", "Edit");
    edit.href = safeUrl(row.dataset.editUrl, "#");
    note.appendChild(edit);
    var refapp = row.querySelector(".mre-refapp-link");
    if (refapp) refapp.replaceWith(note);
    else (row.querySelector(".mre-meta") || row).appendChild(note);
  }

  // Skip siblings without an enabled number input (group headers, locked,
  // saved or placeholder rows, empty state).
  function focusNextRow(row) {
    var popup = row.closest("dialog");
    if (popup) {
      // Nothing follows a popup row; keep focus inside the dialog.
      var close = popup.querySelector("[data-popup-close]");
      if (close) close.focus();
      return;
    }
    for (var next = row.nextElementSibling; next; next = next.nextElementSibling) {
      var input = next.querySelector('input[type="number"]:not(:disabled)');
      if (input) {
        input.focus();
        return;
      }
    }
  }

  // A row saved in the popup is also on the results page behind it: mark it there too.
  // decrementRemaining() counts each code once, so the counter moves by one.
  function markPageRowBehindPopup(row, payload) {
    if (!row.closest("dialog") || !row.dataset.code) return;
    var behind = document.querySelector(
      ".mre-rows form.mre-row[data-code=\"" + CSS.escape(row.dataset.code) + "\"]"
    );
    if (behind && behind.dataset.scored !== "1") markScored(behind, payload);
  }

  function renderFieldErrors(row, errors) {
    var fields = Object.keys(errors);
    setStatus(row, fields.map(function (field) {
      var msgs = errors[field];
      return el("div", "mre-error", field + ": " + (Array.isArray(msgs) ? msgs.join(", ") : String(msgs)));
    }));
    var input = fields.length && row.querySelector('[name="' + fields[0] + '"]');
    if (input) input.focus();
  }

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  // Set by handleResponse when the user confirmed the server's warnings; submitRow resends.
  var resubmitConfirmed = null;

  function handleResponse(row, status, body) {
    if (!isObject(body)) {
      setStatusError(row, "Unexpected response from server.");
    } else if (status === 200 && body.ok === true) {
      markScored(row, body);
      markPageRowBehindPopup(row, body);
      decrementRemaining(row.dataset.code);
      focusNextRow(row);
    } else if (status === 409 && body.reason === "conflict") {
      lockRow(row, "⚠ Updated elsewhere.", body.edit_url, "Resolve");
    } else if (status === 409 && body.reason === "confirm" && Array.isArray(body.warnings)) {
      // Soft checks (#433): points that do not fit the score, a score already cut to the cap.
      var text = body.warnings.map(function (w) { return w.message; }).join("\n\n");
      if (window.confirm(text)) {
        resubmitConfirmed = body.warnings.map(function (w) { return w.code; });
      } else {
        setStatus(row, [el("div", "mre-warn", "Not saved. Check the score.")]);
        var first = row.querySelector('input[type="number"]');
        if (first) first.focus();
      }
    } else if (status === 409 && body.reason === "terminal") {
      lockRow(row, "Match is terminal.", body.edit_url, "Open");
    } else if (status === 423 && body.reason === "archived") {
      setStatusError(row, "Tournament is archived; results are locked.");
    } else if (status === 422 && isObject(body.errors)) {
      renderFieldErrors(row, body.errors);
    } else {
      setStatusError(row, "Unexpected response (" + status + ").");
    }
  }

  function submitRow(row, confirmed) {
    // In-flight guard: a double-click or held Enter must not enqueue two POSTs.
    if (row.dataset.inflight === "1") return;
    row.dataset.inflight = "1";
    var submitButtons = row.querySelectorAll("button[type='submit']");
    submitButtons.forEach(function (b) { b.disabled = true; });

    function release() {
      // saved or locked (409): the row stays disabled until reload
      if (row.dataset.scored === "1" || row.dataset.locked === "1") return;
      row.dataset.inflight = "0";
      submitButtons.forEach(function (b) { b.disabled = false; });
    }

    function field(name) {
      return Number(row.querySelector('[name="' + name + '"]').value);
    }

    fetch(row.dataset.submitUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCookie("csrftoken"),
        "Accept": "application/json",
      },
      body: JSON.stringify({
        home_goals: field("home_goals"),
        away_goals: field("away_goals"),
        version: field("version"),
        confirm: confirmed || [],
      }),
    })
      .then(function (res) {
        return res.json()
          .catch(function () { return null; })
          .then(function (json) { handleResponse(row, res.status, json); });
      })
      .catch(function () { setStatusError(row, "Network error — try again."); })
      .finally(function () {
        release();
        if (resubmitConfirmed) {
          var codes = resubmitConfirmed;
          resubmitConfirmed = null;
          submitRow(row, codes);
        }
      });
  }

  function wire() {
    document.addEventListener("submit", function (event) {
      var row = event.target;
      if (!row.matches || !row.matches("form.mre-row")) return;
      event.preventDefault();
      submitRow(row);
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || !event.target.matches || !event.target.matches('input[type="number"]')) return;
      var form = event.target.closest("form.mre-row");
      if (form) {
        event.preventDefault();
        form.requestSubmit();
      }
    });

    // "/" focuses the in-page jump-to-code input unless the user is already typing somewhere.
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
      var target = event.target;
      if (!target || target.isContentEditable) return;
      if (["INPUT", "TEXTAREA", "SELECT"].indexOf(target.tagName) !== -1) return;
      var jump = document.getElementById("mre-jump-code");
      if (jump) {
        event.preventDefault();
        jump.focus();
        jump.select();
      }
    });
  }

  wire();
})();
