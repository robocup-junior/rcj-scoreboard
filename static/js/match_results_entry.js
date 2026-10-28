// Results-entry grid: per-row JSON submit, a saved row stays in place for
// 60s before it leaves the list, a live "N of M left to score" counter and
// Enter-moves-to-next-row. Text from the network or DOM only ever goes
// through textContent, and every href passes through safeUrl().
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

  // Seconds a saved row stays in the list before it is removed.
  var SCORED_ROW_SECONDS = 60;

  // One fewer match left to score; the pill flips to "All scored" at zero.
  function decrementRemaining() {
    var counter = document.getElementById("mre-remaining");
    if (!counter) return;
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
  // the (now disabled) inputs, Save becomes "Saved", and the Referee-app link
  // becomes Edit plus the countdown. When it runs out the row is removed.
  function markScored(row, payload) {
    row.dataset.scored = "1";
    row.classList.add("is-scored");
    row.querySelectorAll("input, button").forEach(function (node) { node.disabled = true; });
    // Show what was stored, not what was typed.
    ["home_goals", "away_goals"].forEach(function (name) {
      var input = row.querySelector('[name="' + name + '"]');
      if (input && typeof payload[name] === "number") input.value = String(payload[name]);
    });
    var save = row.querySelector(".mre-save");
    if (save) save.textContent = "✓ Saved";
    // The row's role="status" cell carries the warning so screen readers
    // announce it; the meta strip below is not a live region.
    setStatus(row, payload.propagation_failed
      ? [el("div", "mre-warn", "⚠ downstream propagation failed")]
      : []);

    var note = el("span", "mre-saved-note");
    var edit = el("a", "", "Edit");
    edit.href = safeUrl(row.dataset.editUrl, "#");
    var countdown = el("span", "mre-countdown", SCORED_ROW_SECONDS + "s");
    note.appendChild(edit);
    note.appendChild(countdown);
    var refapp = row.querySelector(".mre-refapp-link");
    if (refapp) refapp.replaceWith(note);
    else (row.querySelector(".mre-meta") || row).appendChild(note);

    var seconds = SCORED_ROW_SECONDS;
    var tick = setInterval(function () {
      seconds -= 1;
      countdown.textContent = seconds + "s";
      if (seconds > 0) return;
      clearInterval(tick);
      var parent = row.parentNode;
      row.remove();
      if (parent) pruneOrphanGroupHeaders(parent);
    }, 1000);
  }

  // Drop time-group headers left with no rows beneath them.
  function pruneOrphanGroupHeaders(container) {
    container.querySelectorAll(".mre-time-group").forEach(function (header) {
      var next = header.nextElementSibling;
      if (!next || next.classList.contains("mre-time-group")) header.remove();
    });
  }

  // Skip siblings without an enabled number input (group headers, locked,
  // saved or placeholder rows, empty state).
  function focusNextRow(row) {
    for (var next = row.nextElementSibling; next; next = next.nextElementSibling) {
      var input = next.querySelector('input[type="number"]:not(:disabled)');
      if (input) {
        input.focus();
        return;
      }
    }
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

  function handleResponse(row, status, body) {
    if (!isObject(body)) {
      setStatusError(row, "Unexpected response from server.");
    } else if (status === 200 && body.ok === true) {
      markScored(row, body);
      decrementRemaining();
      focusNextRow(row);
    } else if (status === 409 && body.reason === "conflict") {
      lockRow(row, "⚠ Updated elsewhere.", body.edit_url, "Resolve");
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

  function submitRow(row) {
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
      }),
    })
      .then(function (res) {
        return res.json()
          .catch(function () { return null; })
          .then(function (json) { handleResponse(row, res.status, json); });
      })
      .catch(function () { setStatusError(row, "Network error — try again."); })
      .finally(release);
  }

  function wire() {
    document.querySelectorAll("form.mre-row").forEach(function (row) {
      row.addEventListener("submit", function (event) {
        event.preventDefault();
        submitRow(row);
      });
    });
    var rowsContainer = document.querySelector(".mre-rows");
    if (rowsContainer) {
      rowsContainer.addEventListener("keydown", function (event) {
        if (event.key !== "Enter" || !event.target.matches('input[type="number"]')) return;
        var form = event.target.closest("form.mre-row");
        if (form) {
          event.preventDefault();
          form.requestSubmit();
        }
      });
    }

    // "/" focuses the jump-to-code input unless the user is already typing somewhere.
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

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
  else wire();
})();
