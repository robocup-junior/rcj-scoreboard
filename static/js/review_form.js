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
 * Scoring aids: the chosen range's description under each score bar, a description on hover and
 * focus (CSS), the "Show all range descriptions" switch (on at first, remembered), number keys on
 * the focused question, and the Submit pop-up that lists the required questions still unscored.
 *
 * Without a DOM this file only holds the pure functions (`buildSend`, `statusText`, `rangeFor`,
 * `keyToScore`, `submitDialog`, `showRangesDefault`), which documents/tests/js/review_form.cjs
 * runs; the wiring needs a page with `[data-review-form]`.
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

  /** `send(key, value)` for createAutosave: POST one item as JSON, answer {status, data}. The
   * newest version the page shows (`options.version()`, optional) goes along, so the server can
   * refuse the save that would record a version the reviewer never saw. */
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
          body: JSON.stringify({
            kind: kind,
            key: key.slice(2),
            value: value,
            version: options.version ? options.version() : undefined,
          }),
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

  var RANGES_KEY = "review:show-ranges";
  var KEY_WAIT_MS = 600;

  /** The "Show all range descriptions" switch: on unless the stored value is "0". */
  function showRangesDefault(stored) {
    return stored !== "0";
  }

  /** `question.levels` = [{first, last, description}] (the page's data-levels): the range that
   * holds `value`, or null (a plain scale, no value, or a value in no range). */
  function rangeFor(question, value) {
    if (value === null || value === undefined || value === "") return null;
    var n = Number(value);
    var levels = (question && question.levels) || [];
    for (var i = 0; i < levels.length; i++) {
      if (n >= levels[i].first && n <= levels[i].last) {
        return { first: levels[i].first, last: levels[i].last, description: levels[i].description || "" };
      }
    }
    return null;
  }

  /** The score a digit key picks on `scale` (the allowed numbers), or null. `typed` is the digit
   * pressed just before (within KEY_WAIT_MS): with it, two digits can pick a score of 10 or more. */
  function keyToScore(key, scale, typed) {
    if (!/^[0-9]$/.test(key)) return null;
    if (typed && /^[0-9]$/.test(typed)) {
      var both = Number(typed + key);
      if (scale.indexOf(both) !== -1) return both;
    }
    var n = Number(key);
    return scale.indexOf(n) !== -1 ? n : null;
  }

  /** What the Submit pop-up says. o: {missing: [{title, block_title}], progress: {scored, total}}
   * -> {title, body, lines, action, cancel, blocked} */
  function submitDialog(o) {
    if (o.missing.length) {
      return {
        title: "Required questions are not scored",
        body: [
          o.missing.length === 1
            ? "1 required question has no score yet."
            : o.missing.length + " required questions have no score yet.",
        ],
        lines: o.missing.map(function (m) { return m.title + (m.block_title ? " (" + m.block_title + ")" : ""); }),
        action: "Submit",
        cancel: "Keep scoring",
        blocked: true,
      };
    }
    return {
      title: "Submit this review?",
      body: ["An organizer can reopen it if you need a change."],
      lines: [],
      action: "Submit",
      cancel: "Keep scoring",
      blocked: false,
    };
  }

  var api = {
    buildSend: buildSend,
    statusText: statusText,
    rangeFor: rangeFor,
    keyToScore: keyToScore,
    submitDialog: submitDialog,
    showRangesDefault: showRangesDefault,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  root.ReviewForm = api;

  function getCookie(name) {
    var m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  // The "Show all range descriptions" switch is remembered in this browser (CSS does the hiding).
  function wireShowRanges() {
    var box = document.querySelector("[data-show-ranges]");
    if (!box) return;
    try {
      box.checked = showRangesDefault(localStorage.getItem(RANGES_KEY));
      box.addEventListener("change", function () {
        localStorage.setItem(RANGES_KEY, box.checked ? "1" : "0");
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
        version: function () { return form.dataset.version || null; },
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

    function questionOf(node) {
      return node.closest(".review-question");
    }

    // The chosen range's description under the score bar, whatever the switch says.
    function showRange(question) {
      var line = question.querySelector("[data-score-range]");
      if (!line) return;
      var picked = question.querySelector("input[type=radio]:checked");
      var range = null;
      try {
        range = picked && rangeFor({ levels: JSON.parse(question.dataset.levels || "[]") }, picked.value);
      } catch (e) {
        range = null;
      }
      line.textContent = range && range.description
        ? range.first + (range.last !== range.first ? "\u2013" + range.last : "") + ": " + range.description
        : "";
    }
    form.querySelectorAll(".review-question").forEach(showRange);

    form.addEventListener("change", function (e) {
      var radio = e.target.closest && e.target.closest("input[type=radio][data-question-id]");
      if (!radio) return;
      showRange(questionOf(radio));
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
      showRange(questionOf(bar));
      clearRejected(bar);
      saver.change("q:" + picked.dataset.questionId, null, true);
    });

    // A number key scores the focused question (not while typing in a comment).
    // The digit typed last, per question. A digit that can start a larger score (1 of 10) selects
    // at once but is saved only after KEY_WAIT_MS, so a second digit can still make it 10.
    var typed = { question: null, key: "", at: 0 };
    var held = null; // {radio, timer}: a selected score whose save waits for a second digit
    function releaseHeld() {
      if (!held) return;
      clearTimeout(held.timer);
      var radio = held.radio;
      held = null;
      radio.dispatchEvent(new Event("change", { bubbles: true }));
    }
    form.addEventListener("keydown", function (e) {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      var t = e.target;
      if (t.closest && t.closest("textarea, select, input:not([type=radio])")) return;
      var question = t.closest && questionOf(t);
      if (!question || closed) return;
      var radios = [].slice.call(question.querySelectorAll("input[type=radio]"));
      var scale = radios.map(function (r) { return parseInt(r.value, 10); });
      var same = typed.question === question && Date.now() - typed.at < KEY_WAIT_MS;
      var points = keyToScore(e.key, scale, same ? typed.key : "");
      if (points === null && same) points = keyToScore(e.key, scale, "");
      if (points === null) return;
      e.preventDefault();
      var again = held && held.radio.closest(".review-question") === question;
      if (held && !again) releaseHeld(); // another question: save the held score now
      if (again) { clearTimeout(held.timer); held = null; }
      typed = { question: question, key: e.key, at: Date.now() };
      var radio = radios[scale.indexOf(points)];
      if (radio.checked && !again) return;
      radio.checked = true;
      radio.focus();
      var more = scale.some(function (n) { return n > 9 && String(n).charAt(0) === e.key; });
      if (more && !same) {
        showRange(question);
        held = { radio: radio, timer: setTimeout(releaseHeld, KEY_WAIT_MS) };
      } else {
        radio.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    form.addEventListener("focusin", function (e) {
      if (typed.question && e.target.closest && questionOf(e.target) !== typed.question) {
        typed = { question: null, key: "", at: 0 };
        releaseHeld();
      }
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
      releaseHeld();
      leaving = true;
      saver.flushAll();
    });
    window.addEventListener("beforeunload", function (e) {
      if (saver.pending()) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    // The required questions without a score, as the page shows them.
    function missingQuestions() {
      return [].slice.call(form.querySelectorAll(".review-question[data-required]")).filter(function (q) {
        return !q.querySelector("input[type=radio]:checked");
      }).map(function (q) {
        var block = q.closest("[data-block-title]");
        return { question_id: q.dataset.question, title: q.dataset.title, block_title: block ? block.dataset.blockTitle : "" };
      });
    }

    // Each missing question in the pop-up becomes a link that closes it and goes to the question.
    function linkMissing(missing) {
      var open = root.rcj.dialog.current;
      if (!open) return;
      open.node.querySelectorAll('[data-rcj="lines"] li').forEach(function (li, i) {
        var link = document.createElement("a");
        link.href = "#";
        link.textContent = li.textContent;
        link.addEventListener("click", function (e) {
          e.preventDefault();
          open.finish({ ok: false, ticks: {}, value: null, suppress: [] });
          var tab = document.getElementById("review-tab-scores");
          if (tab && tab.getAttribute("aria-selected") !== "true") tab.click();
          var question = form.querySelector('.review-question[data-question="' + missing[i].question_id + '"]');
          if (!question) return;
          question.scrollIntoView({ behavior: "smooth", block: "center" });
          var first = question.querySelector("input[type=radio]");
          if (first) first.focus({ preventScroll: true });
        });
        li.textContent = "";
        li.appendChild(link);
      });
    }

    function progress() {
      var total = form.querySelectorAll(".review-question").length;
      return { scored: total - form.querySelectorAll(".review-question:not(:has(input:checked))").length, total: total };
    }

    // Asks with the pop-up; resolves true when the reviewer confirms (never when blocked).
    function askSubmit(missing) {
      var ui = submitDialog({ missing: missing, progress: progress() });
      var ask = root.rcj.dialog.ask({
        title: ui.title, body: ui.body, lines: ui.lines, action: ui.action, cancel: ui.cancel,
        tone: ui.blocked ? "red" : undefined, modal: true, actionDisabled: ui.blocked,
      });
      if (ui.blocked) linkMissing(missing);
      return ask.then(function (answer) { return !!answer.ok; });
    }

    var busy = false;
    var navigating = false;
    function submitReview(button) {
      if (busy || closed || !root.rcj || !root.rcj.dialog) return;
      busy = true;
      releaseHeld();
      var andNext = button.hasAttribute("data-and-next");
      var buttons = document.querySelectorAll("[data-review-submit]");
      function off(disabled) { buttons.forEach(function (b) { b.disabled = disabled; }); }
      off(true);
      saver.flushAll().then(function () {
        if (saver.pending()) {
          say("Some scores are not saved yet. Check your connection and try again.", true);
          return null;
        }
        // Not disabled while the pop-up is open: it returns focus to the button.
        off(false);
        return askSubmit(missingQuestions()).then(function (ok) {
          if (!ok) return null;
          off(true);
          return fetch(form.dataset.submitUrl, {
            method: "POST",
            credentials: "same-origin",
            headers: {
              Accept: "application/json",
              "Content-Type": "application/json",
              "X-CSRFToken": getCookie("csrftoken"),
            },
            // The newest version this page shows: the server refuses when the team has since
            // handed in a newer one, so the reviewer never submits over changes they did not see.
            body: JSON.stringify({ version: form.dataset.version || null }),
          }).then(function (res) {
            return res.json().catch(function () { return {}; }).then(function (data) {
              if (res.status === 200) {
                navigating = true;
                if (andNext && data.next_url) window.location.assign(data.next_url);
                else window.location.reload();
                return null;
              }
              off(false);
              if (res.status === 400 && data.missing) return askSubmit(data.missing);
              say(data.error || "Could not submit. Try again.", true);
              return null;
            });
          });
        });
      }).catch(function () {
        say("Could not submit: no connection. Try again.", true);
      }).then(function () {
        if (navigating) return;
        busy = false;
        off(false);
      });
    }

    document.querySelectorAll("[data-review-submit]").forEach(function (button) {
      button.addEventListener("click", function () { submitReview(button); });
    });
  }

  function start() {
    wireShowRanges();
    var form = document.querySelector("[data-review-form]");
    if (form && root.PortalForm) init(form);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})(typeof window !== "undefined" ? window : globalThis);
