/**
 * The review page's saving (templates/documents/review_form.html).
 *
 * Every score and comment is one autosave item (`q:<question id>`, `c:<block id>`, `c:overall`)
 * kept by `PortalForm.createAutosave` (static/js/portal_form.js): a failed save (network, 5xx,
 * expired session) keeps the value on the page and is retried with growing waits; a refused one
 * (400) stays marked until it changes; "submitted meanwhile" (409) stops saving and says why.
 * A click on a score saves at once; comment text after the delay and when it loses focus;
 * everything is flushed when the page is hidden or left.
 *
 * Without a DOM this file only holds `buildSend` and `statusText`, which
 * documents/tests/js/review_form.cjs runs; the wiring needs a page with `[data-review-form]`.
 */
(function (root) {
  "use strict";

  var STATUS = {
    saving: "Saving…",
    pending: "Saving…",
    saved: "Saved",
    failed: "Not saved, retrying…",
    auth: "Not saved: sign in again",
    rejected: "Not saved: check the marked scores",
  };

  var NO_LONGER = "Not saved: you can no longer review this team (reload)";
  var ARCHIVED = "Not saved: the tournament is archived";

  function statusText(summary) {
    return STATUS[summary] || STATUS.saved;
  }

  /** `send(key, value)` for createAutosave: POST one item as JSON, answer {status, data}. */
  function buildSend(options) {
    return function (key, value) {
      var kind = key.charAt(0) === "q" ? "score" : "comment";
      return options
        .fetch(options.url, {
          method: "POST",
          credentials: "same-origin",
          keepalive: options.keepalive ? options.keepalive() : false,
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRFToken": options.csrf(),
          },
          body: JSON.stringify({ kind: kind, key: key.slice(2), value: value }),
        })
        .then(function (res) {
          // Not about the value, and trying again cannot help: stop saving (createAutosave
          // stops on 409) and say why.
          if (res.status === 403) return { status: 409, data: { error: NO_LONGER } };
          if (res.status === 423) return { status: 409, data: { error: ARCHIVED } };
          // The session ended: fetch followed the redirect to the sign-in page.
          if (res.redirected) return { status: 401, data: {} };
          return res.json().catch(function () { return {}; }).then(function (data) {
            return { status: res.status, data: data };
          });
        });
    };
  }

  var api = { buildSend: buildSend, statusText: statusText };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  root.ReviewForm = api;

  function getCookie(name) {
    var m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  // The "Hide range descriptions" switch is remembered in this browser (CSS does the hiding).
  function wireHideLegend() {
    var hide = document.querySelector("[data-hide-legend]");
    if (!hide) return;
    try {
      hide.checked = localStorage.getItem("review-hide-legend") === "1";
      hide.addEventListener("change", function () {
        localStorage.setItem("review-hide-legend", hide.checked ? "1" : "0");
      });
    } catch (e) {
      /* storage blocked: the switch still works for this page */
    }
  }

  function init(form) {
    // The status line and Submit live in the page's bottom bar, outside the form.
    var status = document.querySelector("[data-autosave-status]");
    var leaving = false;
    var closed = false;

    function say(text, bad) {
      if (!status) return;
      status.textContent = text;
      status.classList.toggle("text-danger", !!bad);
    }

    function scoreValue(qid) {
      var picked = form.querySelector('input[type=radio][data-question-id="' + qid + '"]:checked');
      return picked ? parseInt(picked.value, 10) : null;
    }

    // A refused score marks its question until the score changes.
    function markRejected(key, message) {
      if (key.charAt(0) !== "q") return;
      var bar = form.querySelector('input[data-question-id="' + key.slice(2) + '"]');
      bar = bar && bar.closest(".score-bar");
      if (!bar) return;
      clearRejected(bar);
      bar.classList.add("is-invalid");
      bar.setAttribute("aria-invalid", "true");
      var note = document.createElement("div");
      note.className = "text-danger small";
      note.setAttribute("data-score-error", "");
      note.textContent = message;
      bar.parentNode.insertBefore(note, bar.nextSibling);
    }

    function clearRejected(bar) {
      bar.classList.remove("is-invalid");
      bar.removeAttribute("aria-invalid");
      var note = bar.nextElementSibling;
      if (note && note.hasAttribute("data-score-error")) note.remove();
    }

    var saver = root.PortalForm.createAutosave({
      send: buildSend({
        fetch: function (url, init) { return fetch(url, init); },
        url: form.dataset.saveUrl,
        csrf: function () { return getCookie("csrftoken"); },
        keepalive: function () { return leaving; },
      }),
      getDelay: function () { return 1; },
      setTimer: function (fn, ms) { return setTimeout(fn, ms); },
      clearTimer: function (id) { clearTimeout(id); },
      on: {
        state: function (summary) {
          if (!closed) say(statusText(summary), summary === "failed" || summary === "auth" || summary === "rejected");
        },
        error: function (key, message) {
          say("Not saved: " + message, true);
          markRejected(key, message);
        },
        refused: function (message) {
          closed = true;
          say(message, true);
        },
      },
    });

    var seen = {};
    function track(key, value) {
      if (!seen[key]) {
        seen[key] = true;
        saver.init(key, value, "");
      }
    }

    form.querySelectorAll("input[type=radio][data-question-id]").forEach(function (radio) {
      track("q:" + radio.dataset.questionId, scoreValue(radio.dataset.questionId));
    });
    form.querySelectorAll("[data-review-comment]").forEach(function (box) {
      track("c:" + box.dataset.reviewComment, box.value);
    });

    form.addEventListener("change", function (e) {
      var radio = e.target.closest && e.target.closest("input[type=radio][data-question-id]");
      if (!radio) return;
      clearRejected(radio.closest(".score-bar"));
      saver.change("q:" + radio.dataset.questionId, parseInt(radio.value, 10), true);
    });

    // The reset button beside each score bar clears that question's score (saved empty).
    form.addEventListener("click", function (e) {
      var reset = e.target.closest("[data-score-reset]");
      if (!reset) return;
      var bar = reset.closest(".score-bar");
      var picked = bar && bar.querySelector("input[type=radio]:checked");
      if (!picked) return;
      picked.checked = false;
      clearRejected(bar);
      saver.change("q:" + picked.dataset.questionId, null, true);
    });

    form.addEventListener("input", function (e) {
      var box = e.target.closest && e.target.closest("[data-review-comment]");
      if (box) saver.change("c:" + box.dataset.reviewComment, box.value, false);
    });
    form.addEventListener("focusout", function (e) {
      var box = e.target.closest && e.target.closest("[data-review-comment]");
      if (box) saver.flush("c:" + box.dataset.reviewComment);
    });

    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "hidden") {
        leaving = true;
        saver.flushAll();
        leaving = false;
      }
    });
    window.addEventListener("pagehide", function () {
      leaving = true;
      saver.flushAll();
    });
    window.addEventListener("beforeunload", function (e) {
      if (saver.pending()) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    var submit = document.querySelector("[data-review-submit]");
    if (submit) {
      submit.addEventListener("click", function () {
        if (submit.disabled || closed) return;
        var ask = root.rcj && root.rcj.dialog
          ? root.rcj.dialog.confirm({
              body: "Submit this review? After submitting you can no longer change it.",
              action: "Submit",
              anchor: submit,
            })
          : Promise.resolve(true);
        ask.then(function (ok) {
          if (!ok) return null;
          submit.disabled = true;
          return saver.flushAll().then(function () {
            if (saver.pending()) {
              say("Some scores are not saved yet. Check your connection and try again.", true);
              submit.disabled = false;
              return null;
            }
            return fetch(form.dataset.submitUrl, {
              method: "POST",
              credentials: "same-origin",
              headers: { Accept: "application/json", "X-CSRFToken": getCookie("csrftoken") },
            }).then(function (res) {
              return res.json().catch(function () { return {}; }).then(function (data) {
                if (res.status === 200) {
                  if (data.next_url) window.location.assign(data.next_url);
                  else window.location.reload();
                  return;
                }
                submit.disabled = false;
                if (res.status === 400 && data.missing) {
                  say(
                    "Score every required question first: " +
                      data.missing.map(function (m) { return m.title; }).join(", "),
                    true
                  );
                } else {
                  say(data.error || "Could not submit. Try again.", true);
                }
              });
            });
          });
        }).catch(function () {
          submit.disabled = false;
          say("Could not submit: no connection. Try again.", true);
        });
      });
    }
  }

  function start() {
    wireHideLegend();
    var form = document.querySelector("[data-review-form]");
    if (form && root.PortalForm) init(form);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})(typeof window !== "undefined" ? window : globalThis);
