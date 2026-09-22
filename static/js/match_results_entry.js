// Results-entry grid: per-row JSON submit, 60s ghost/undo list and
// Enter-moves-to-next-row. Text from the network or DOM only ever goes
// through textContent, and every href passes through safeUrl().
(function () {
  "use strict";

  function getCookie(name) {
    var m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  function statusCell(row) {
    return row.querySelector(".mre-status");
  }

  function clearStatus(cell) {
    while (cell && cell.firstChild) cell.removeChild(cell.firstChild);
  }

  function setStatusNodes(row /* , ...nodes */) {
    var cell = statusCell(row);
    if (!cell) return;
    clearStatus(cell);
    for (var i = 1; i < arguments.length; i++) cell.appendChild(arguments[i]);
  }

  function setStatusError(row, message) {
    var div = document.createElement("div");
    div.className = "mre-error";
    div.textContent = message;
    setStatusNodes(row, div);
  }

  function disableRow(row) {
    row.querySelectorAll("input, button").forEach(function (el) { el.disabled = true; });
  }

  // Accept only same-origin paths or http(s) URLs; reject javascript:, data:
  // and scheme-relative ("//evil") values a server bug could hand us.
  function isSafeUrl(value) {
    if (typeof value !== "string" || value === "") return false;
    if (value.startsWith("//")) return false;
    if (value.charAt(0) === "/") return true;
    return /^https?:\/\//i.test(value);
  }

  function safeUrl(candidate, fallback) {
    if (isSafeUrl(candidate)) return candidate;
    if (isSafeUrl(fallback)) return fallback;
    return "#";
  }

  function lockRow(row, message, href, label) {
    disableRow(row);
    var text = document.createTextNode(message + " ");
    var a = document.createElement("a");
    a.href = safeUrl(href, row.dataset.editUrl);
    a.textContent = label;
    setStatusNodes(row, text, a);
  }

  function buildGhostItem(payload, editUrl) {
    var li = document.createElement("li");
    li.className = "mre-ghost-item";
    var code = document.createElement("span");
    code.className = "lg-code";
    code.textContent = payload.code;
    var score = document.createElement("strong");
    score.textContent = payload.home_goals + " : " + payload.away_goals;
    var edit = document.createElement("a");
    edit.href = safeUrl(editUrl, "#");
    edit.textContent = "Edit";
    var countdown = document.createElement("span");
    countdown.className = "mre-countdown";
    countdown.textContent = "60s";
    [code, score, edit, countdown].forEach(function (node, i) {
      if (i) li.appendChild(document.createTextNode(" "));
      li.appendChild(node);
    });
    if (payload.propagation_failed) {
      var warn = document.createElement("span");
      warn.className = "mre-warn";
      warn.textContent = " ⚠ downstream propagation failed";
      li.appendChild(warn);
    }
    return { li: li, countdown: countdown };
  }

  function prependGhost(payload, editUrl) {
    var list = document.getElementById("mre-ghost");
    if (!list) return;
    var built = buildGhostItem(payload, editUrl);
    list.insertBefore(built.li, list.firstChild);
    var seconds = 60;
    function remove() {
      clearInterval(tick);
      if (built.li.parentNode) built.li.parentNode.removeChild(built.li);
    }
    var tick = setInterval(function () {
      seconds -= 1;
      built.countdown.textContent = seconds + "s";
      if (seconds <= 0) remove();
    }, 1000);
    setTimeout(remove, 60000);
  }

  // Drop time-group headers left with no rows beneath them.
  function pruneOrphanGroupHeaders(container) {
    var headers = container.querySelectorAll(".mre-time-group");
    for (var i = 0; i < headers.length; i++) {
      var h = headers[i];
      var next = h.nextElementSibling;
      if (!next || next.classList.contains("mre-time-group")) h.parentNode.removeChild(h);
    }
  }

  // Skip siblings without a number input (group headers, locked rows, empty state).
  function focusNextRow(row) {
    var next = row.nextElementSibling;
    while (next) {
      var input = next.querySelector && next.querySelector('input[type="number"]');
      if (input) {
        input.focus();
        return;
      }
      next = next.nextElementSibling;
    }
  }

  function renderFieldErrors(row, errors) {
    var cell = statusCell(row);
    if (!cell) return;
    clearStatus(cell);
    Object.keys(errors).forEach(function (field) {
      var div = document.createElement("div");
      div.className = "mre-error";
      var msgs = errors[field];
      div.textContent = field + ": " + (Array.isArray(msgs) ? msgs.join(", ") : String(msgs));
      cell.appendChild(div);
    });
    var first = Object.keys(errors)[0];
    if (first) {
      var input = row.querySelector('[name="' + first + '"]');
      if (input && typeof input.focus === "function") input.focus();
    }
  }

  function isObject(v) {
    return v !== null && typeof v === "object" && !Array.isArray(v);
  }

  function handleResponse(row, status, body) {
    if (!isObject(body)) {
      setStatusError(row, "Unexpected response from server.");
      return;
    }
    if (status === 200 && body.ok === true) {
      var parent = row.parentNode;
      prependGhost(body, row.dataset.editUrl);
      focusNextRow(row);
      if (parent) {
        parent.removeChild(row);
        pruneOrphanGroupHeaders(parent);
      }
    } else if (status === 409 && body.reason === "conflict") {
      lockRow(row, "⚠ Updated elsewhere.", body.edit_url, "Resolve");
    } else if (status === 409 && body.reason === "terminal") {
      lockRow(row, "Match is terminal.", body.edit_url, "Open");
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

    var body = JSON.stringify({
      home_goals: Number(row.querySelector('[name="home_goals"]').value),
      away_goals: Number(row.querySelector('[name="away_goals"]').value),
      version: Number(row.querySelector('[name="version"]').value),
    });
    fetch(row.dataset.submitUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": getCookie("csrftoken"), "Accept": "application/json" },
      body: body,
    })
      .then(function (res) {
        return res.json().then(function (json) {
          return { status: res.status, body: json };
        }).catch(function () {
          return { status: res.status, body: null };
        });
      })
      .then(function (r) { handleResponse(row, r.status, r.body); })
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
        if (event.key === "Enter" && event.target && event.target.matches('input[type="number"]')) {
          var form = event.target.closest("form.mre-row");
          if (form) {
            event.preventDefault();
            form.requestSubmit();
          }
        }
      });
    }

    // "/" focuses the jump-to-code input unless the user is already typing somewhere.
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/") return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      var t = event.target;
      if (!t) return;
      var tag = t.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (t.isContentEditable) return;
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
