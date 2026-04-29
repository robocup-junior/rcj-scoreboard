/*
 * Results-entry grid (#28): per-row submit interception, 60s ghost
 * list, Enter-moves-to-next-row. Vanilla JS, no dependencies. The
 * ".match-stepper" +/- buttons are handled by match_stepper.js;
 * this module only concerns itself with the row submit lifecycle.
 *
 * Hardening rules for future edits:
 *   - text from the network or DOM goes through `textContent`, never
 *     `innerHTML`;
 *   - URL-bearing attributes (`a.href`) go through `safeUrl()` so
 *     scheme/origin checks live in one place rather than spread across
 *     branches.
 */
(function () {
  "use strict";

  function getCookie(name) {
    var m = document.cookie.match(
      new RegExp("(?:^|; )" + name + "=([^;]*)")
    );
    return m ? decodeURIComponent(m[1]) : "";
  }

  function statusCell(row) {
    // The form element IS the row container in the scorecard layout, so
    // the status slot is a direct child rather than a sibling cell.
    return row.querySelector(".mre-status");
  }

  function clearStatus(cell) {
    while (cell && cell.firstChild) cell.removeChild(cell.firstChild);
  }

  function setStatusNodes(row /* , ...nodes */) {
    var cell = statusCell(row);
    if (!cell) return;
    clearStatus(cell);
    for (var i = 1; i < arguments.length; i++) {
      cell.appendChild(arguments[i]);
    }
  }

  function setStatusError(row, message) {
    var div = document.createElement("div");
    div.className = "mre-error";
    div.textContent = message;
    setStatusNodes(row, div);
  }

  function disableRow(row) {
    row.querySelectorAll("input, button").forEach(function (el) {
      el.disabled = true;
    });
  }

  function isSafeUrl(value) {
    // Defense in depth: a server-provided URL must look like a same-origin
    // path or an http(s) URL. Reject javascript:, data:, scheme-relative
    // ("//evil.com/x", which a browser treats as cross-origin), and
    // anything else that a future server bug could turn into an executable
    // href on click.
    if (typeof value !== "string" || value === "") return false;
    if (value.startsWith("//")) return false;
    if (value.charAt(0) === "/") return true;
    if (/^https?:\/\//i.test(value)) return true;
    return false;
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

    li.appendChild(code);
    li.appendChild(document.createTextNode(" "));
    li.appendChild(score);
    li.appendChild(document.createTextNode(" "));
    li.appendChild(edit);
    li.appendChild(document.createTextNode(" "));
    li.appendChild(countdown);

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
    var tick = setInterval(function () {
      seconds -= 1;
      built.countdown.textContent = seconds + "s";
      if (seconds <= 0) {
        clearInterval(tick);
        if (built.li.parentNode) built.li.parentNode.removeChild(built.li);
      }
    }, 1000);
    setTimeout(function () {
      clearInterval(tick);
      if (built.li.parentNode) built.li.parentNode.removeChild(built.li);
    }, 60000);
  }

  function pruneOrphanGroupHeaders(container) {
    // After a row is removed, a time-group header may be left with no
    // rows underneath it. Hide any header whose immediate following
    // sibling is another header or nothing.
    var headers = container.querySelectorAll(".mre-time-group");
    for (var i = 0; i < headers.length; i++) {
      var h = headers[i];
      var next = h.nextElementSibling;
      if (!next || next.classList.contains("mre-time-group")) {
        h.parentNode.removeChild(h);
      }
    }
  }

  function focusNextRow(row) {
    // Walk forward through siblings (the .mre-rows container interleaves
    // form rows with .mre-time-group separators and locked rows). Skip
    // any element that doesn't contain a number input — group headers,
    // empty-state messages, locked placeholder rows.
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
      var joined = Array.isArray(msgs) ? msgs.join(", ") : String(msgs);
      div.textContent = field + ": " + joined;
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
    // Defensive: anything other than a plain object body is treated as
    // a misbehaving response (HTML error page, null, array, etc.). We
    // never trust shape — every branch checks before dereferencing.
    if (!isObject(body)) {
      setStatusError(row, "Unexpected response from server.");
      return;
    }
    if (status === 200 && body.ok === true) {
      var editUrl = row.dataset.editUrl;
      var parent = row.parentNode;
      prependGhost(body, editUrl);
      focusNextRow(row);
      if (parent) {
        parent.removeChild(row);
        pruneOrphanGroupHeaders(parent);
      }
      return;
    }
    if (status === 409 && body.reason === "conflict") {
      lockRow(row, "⚠ Updated elsewhere.", body.edit_url, "Resolve");
      return;
    }
    if (status === 409 && body.reason === "terminal") {
      lockRow(row, "Match is terminal.", body.edit_url, "Open");
      return;
    }
    if (status === 422 && isObject(body.errors)) {
      renderFieldErrors(row, body.errors);
      return;
    }
    setStatusError(row, "Unexpected response (" + status + ").");
  }

  function submitRow(row) {
    // In-flight guard: a double-click on Save or a held-down Enter must
    // not enqueue two POSTs. We mark the row, disable submit buttons,
    // and clear both in finally regardless of outcome.
    if (row.dataset.inflight === "1") return;
    row.dataset.inflight = "1";
    var submitButtons = row.querySelectorAll("button[type='submit']");
    submitButtons.forEach(function (b) { b.disabled = true; });

    function release() {
      // The success path detaches the row; release only if it survives.
      if (!row.isConnected) return;
      row.dataset.inflight = "0";
      submitButtons.forEach(function (b) { b.disabled = false; });
    }

    var url = row.dataset.submitUrl;
    var hg = row.querySelector('[name="home_goals"]').value;
    var ag = row.querySelector('[name="away_goals"]').value;
    var version = row.querySelector('[name="version"]').value;
    var body = JSON.stringify({
      home_goals: Number(hg),
      away_goals: Number(ag),
      version: Number(version),
    });
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCookie("csrftoken"),
        "Accept": "application/json",
      },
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
      .catch(function () {
        setStatusError(row, "Network error — try again.");
      })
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
        if (event.key === "Enter" &&
            event.target &&
            event.target.matches('input[type="number"]')) {
          var form = event.target.closest("form.mre-row");
          if (form) {
            event.preventDefault();
            form.requestSubmit();
          }
        }
      });
    }

    // "/" focuses the jump-to-match-code input. Skip when an input,
    // textarea, or contenteditable already has focus so we don't
    // hijack typing inside scores.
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

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
