// Results-entry grid: per-row JSON submit, 60s ghost/undo list and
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
    row.querySelectorAll("input, button").forEach(function (node) { node.disabled = true; });
    var link = el("a", "", label);
    link.href = safeUrl(href, row.dataset.editUrl);
    setStatus(row, [document.createTextNode(message + " "), link]);
  }

  function prependGhost(payload, editUrl) {
    var list = document.getElementById("mre-ghost");
    if (!list) return;
    var li = el("li", "mre-ghost-item");
    var edit = el("a", "", "Edit");
    edit.href = safeUrl(editUrl, "#");
    var countdown = el("span", "mre-countdown", "60s");
    [
      el("span", "lg-code", payload.code),
      el("strong", "", payload.home_goals + " : " + payload.away_goals),
      edit,
      countdown,
    ].forEach(function (node, i) {
      if (i) li.appendChild(document.createTextNode(" "));
      li.appendChild(node);
    });
    if (payload.propagation_failed) {
      li.appendChild(el("span", "mre-warn", " ⚠ downstream propagation failed"));
    }
    list.insertBefore(li, list.firstChild);

    var seconds = 60;
    function remove() {
      clearInterval(tick);
      li.remove();
    }
    var tick = setInterval(function () {
      seconds -= 1;
      countdown.textContent = seconds + "s";
      if (seconds <= 0) remove();
    }, 1000);
    setTimeout(remove, 60000);
  }

  // Drop time-group headers left with no rows beneath them.
  function pruneOrphanGroupHeaders(container) {
    container.querySelectorAll(".mre-time-group").forEach(function (header) {
      var next = header.nextElementSibling;
      if (!next || next.classList.contains("mre-time-group")) header.remove();
    });
  }

  // Skip siblings without a number input (group headers, locked rows, empty state).
  function focusNextRow(row) {
    for (var next = row.nextElementSibling; next; next = next.nextElementSibling) {
      var input = next.querySelector('input[type="number"]');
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
      var parent = row.parentNode;
      prependGhost(body, row.dataset.editUrl);
      focusNextRow(row);
      if (parent) {
        row.remove();
        pruneOrphanGroupHeaders(parent);
      }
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
      if (!row.isConnected) return; // the success path detached the row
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
