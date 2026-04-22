/*
 * Results-entry grid (#28): per-row submit interception, 60s ghost
 * list, Enter-moves-to-next-row. Vanilla JS, no dependencies. The
 * ".match-stepper" +/- buttons are handled by match_stepper.js;
 * this module only concerns itself with the row submit lifecycle.
 */
(function () {
  "use strict";

  function getCookie(name) {
    var m = document.cookie.match(
      new RegExp("(?:^|; )" + name + "=([^;]*)")
    );
    return m ? decodeURIComponent(m[1]) : "";
  }

  function fillStatus(row, html) {
    var tr = row.closest("tr");
    if (!tr) return;
    var cell = tr.querySelector(".mre-status");
    if (cell) cell.innerHTML = html;
  }

  function disableRow(row) {
    row.querySelectorAll("input, button").forEach(function (el) {
      el.disabled = true;
    });
  }

  function prependGhost(code, homeGoals, awayGoals, editUrl, propagationFailed) {
    var list = document.getElementById("mre-ghost");
    if (!list) return;
    var li = document.createElement("li");
    li.className = "mre-ghost-item";
    li.innerHTML =
      '<span class="lg-code">' + code + "</span> " +
      '<strong>' + homeGoals + " : " + awayGoals + "</strong> " +
      '<a href="' + editUrl + '">Edit</a> ' +
      '<span class="mre-countdown">60s</span>' +
      (propagationFailed
        ? ' <span class="mre-warn">&#9888; downstream propagation failed</span>'
        : "");
    list.insertBefore(li, list.firstChild);
    var seconds = 60;
    var countdown = li.querySelector(".mre-countdown");
    var tick = setInterval(function () {
      seconds -= 1;
      if (countdown) countdown.textContent = seconds + "s";
      if (seconds <= 0) {
        clearInterval(tick);
        if (li.parentNode) li.parentNode.removeChild(li);
      }
    }, 1000);
    setTimeout(function () {
      clearInterval(tick);
      if (li.parentNode) li.parentNode.removeChild(li);
    }, 60000);
  }

  function focusNextRow(row) {
    var tr = row.closest("tr");
    if (!tr) return;
    var next = tr.nextElementSibling;
    while (next) {
      var input = next.querySelector('input[type="number"]');
      if (input) {
        input.focus();
        return;
      }
      next = next.nextElementSibling;
    }
  }

  function renderFieldErrors(row, errors) {
    var lines = Object.keys(errors).map(function (field) {
      return field + ": " + errors[field].join(", ");
    });
    fillStatus(row, lines.map(function (l) {
      return '<div class="mre-error">' + l + "</div>";
    }).join(""));
    var first = Object.keys(errors)[0];
    if (first) {
      var input = row.querySelector('[name="' + first + '"]');
      if (input && typeof input.focus === "function") input.focus();
    }
  }

  function handleResponse(row, status, body) {
    if (status === 200 && body && body.ok) {
      var editUrl = row.dataset.editUrl;
      var tr = row.closest("tr");
      prependGhost(
        body.code,
        body.home_goals,
        body.away_goals,
        editUrl,
        !!body.propagation_failed
      );
      focusNextRow(row);
      if (tr && tr.parentNode) tr.parentNode.removeChild(tr);
      return;
    }
    if (status === 409 && body && body.reason === "conflict") {
      disableRow(row);
      fillStatus(row,
        "&#9888; Updated elsewhere. " +
        '<a href="' + body.edit_url + '">Resolve</a>.');
      return;
    }
    if (status === 409 && body && body.reason === "terminal") {
      disableRow(row);
      fillStatus(row,
        "Match is terminal. " +
        '<a href="' + body.edit_url + '">Open</a>.');
      return;
    }
    if (status === 422 && body && body.errors) {
      renderFieldErrors(row, body.errors);
      return;
    }
    fillStatus(row, '<div class="mre-error">Unexpected response.</div>');
  }

  function submitRow(row) {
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
        fillStatus(row,
          '<div class="mre-error">Network error — try again.</div>');
      });
  }

  function wire() {
    document.querySelectorAll("form.mre-row").forEach(function (row) {
      row.addEventListener("submit", function (event) {
        event.preventDefault();
        submitRow(row);
      });
    });
    var table = document.querySelector(".mre-table");
    if (table) {
      table.addEventListener("keydown", function (event) {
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
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
