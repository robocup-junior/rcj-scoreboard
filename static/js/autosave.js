/**
 * Autosave shared by the team portal's document form and the review page: `createAutosave` keeps
 * one record per item (value, revision, timer), saves what changed after the delay, retries with
 * growing waits, and tells the page how it went. `postJson` is the one JSON POST both pages use.
 * No DOM here, so documents/tests/js/*.cjs run it in node.
 */
(function (root) {
  "use strict";

  if (typeof module !== "undefined" && module.exports) require("./i18n.js");

  function sameValue(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }

  /**
   * options.send(questionId, value, baseRevision) -> Promise<{status, data}>
   * options.getDelay() -> seconds; options.setTimer(fn, ms) / options.clearTimer(id)
   * options.on: {state(summary), saved(qid, data), conflict(qid, data), error(qid, message),
   *   failed(qid), refused(message)}; every callback is optional.
   */
  function createAutosave(options) {
    const on = options.on || {};
    const questions = {};
    let stopped = false;

    function record(qid) {
      if (!questions[qid]) {
        questions[qid] = {
          value: null, saved: null, revision: "", dirty: false, saving: false,
          // failure: null, or "network" / "server" / "auth" (a retry is scheduled) or
          // "rejected" (the server refused this answer; it has to change).
          failure: null, rejected: null, attempts: 0,
          again: false, timer: null, promise: null,
        };
      }
      return questions[qid];
    }

    function summary() {
      const all = Object.keys(questions).map(function (qid) { return questions[qid]; });
      const retrying = all.filter(function (q) { return q.failure && q.failure !== "rejected"; });
      if (retrying.some(function (q) { return q.failure === "auth"; })) return "auth";
      if (retrying.length) return "failed";
      if (all.some(function (q) { return q.failure === "rejected"; })) return "rejected";
      if (all.some(function (q) { return q.saving; })) return "saving";
      if (all.some(function (q) { return q.dirty; })) return "pending";
      return "saved";
    }

    function announce() {
      if (on.state) on.state(summary());
    }

    function clearTimer(q) {
      if (q.timer !== null) options.clearTimer(q.timer);
      q.timer = null;
    }

    // Try again after the autosave delay, doubling each time (at most 60 s).
    function retry(q, qid, kind) {
      q.failure = kind;
      const wait = Math.min(options.getDelay() * 1000 * Math.pow(2, q.attempts), 60000);
      q.attempts += 1;
      if (on.failed) on.failed(qid, kind);
      q.timer = options.setTimer(function () { q.timer = null; save(qid); }, wait);
    }

    function save(qid) {
      const q = record(qid);
      if (stopped) return Promise.resolve();
      if (q.saving) {
        q.again = true;
        return q.promise;
      }
      clearTimer(q);
      q.saving = true;
      q.again = false;
      const sent = q.value;
      announce();
      q.promise = options.send(qid, sent, q.revision).then(function (res) {
        q.saving = false;
        if (res.status === 200) {
          q.failure = null;
          q.attempts = 0;
          q.revision = res.data.revision;
          q.saved = sent;
          q.dirty = !sameValue(q.value, sent);
          if (on.saved) on.saved(qid, res.data);
          if (res.data.conflict && on.conflict) on.conflict(qid, res.data);
        } else if (res.status === 409 || res.status === 423) {
          stopped = true;
          q.dirty = false;
          if (on.refused) on.refused(res.status === 423 ? gettext("The tournament is archived.") : (res.data && res.data.error) || gettext("This document is closed."));
        } else if (res.status === 400) {
          // The server read the answer and said no: the person has to change it.
          q.failure = "rejected";
          q.rejected = sent;
          if (on.error) on.error(qid, (res.data && res.data.error) || gettext("Could not save this answer."));
        } else {
          // 5xx, or 401/403 (the session or CSRF token is gone) or a proxy's page: not about
          // the answer, so keep it and try again.
          retry(q, qid, res.status === 401 || res.status === 403 ? "auth" : "server");
        }
      }, function () {
        q.saving = false;
        retry(q, qid, "network");
      }).then(function () {
        if (!stopped && !q.failure && (q.again || (q.dirty && !sameValue(q.value, q.saved)))) {
          return save(qid);
        }
        announce();
      });
      return q.promise;
    }

    const api = {
      /** The value and revision the page was loaded with. */
      init: function (qid, value, revision) {
        const q = record(qid);
        q.value = value;
        q.saved = value;
        q.revision = revision || "";
      },
      /** The question's value changed. `immediate`: save now; else after the autosave delay. */
      change: function (qid, value, immediate) {
        if (stopped) return Promise.resolve();
        const q = record(qid);
        q.value = value;
        q.failure = null;
        q.rejected = null;
        q.attempts = 0;
        clearTimer(q);
        if (sameValue(value, q.saved)) {
          q.dirty = false;
          announce();
          return Promise.resolve();
        }
        q.dirty = true;
        announce();
        if (immediate) return save(qid);
        q.timer = options.setTimer(function () { q.timer = null; save(qid); }, options.getDelay() * 1000);
        return Promise.resolve();
      },
      /** Save the question now if it changed (it lost focus). */
      flush: function (qid) {
        const q = record(qid);
        if (stopped || !q.dirty) return q.promise || Promise.resolve();
        // A refused answer is not sent again until it changes.
        if (q.rejected !== null && sameValue(q.rejected, q.value)) return Promise.resolve();
        return save(qid);
      },
      // Safe to pass around unbound (the page hands `saver.flushAll` on).
      flushAll: function () {
        return Promise.all(Object.keys(questions).map(function (qid) {
          return api.flush(qid);
        }));
      },
      /** Something is unsaved or failed. */
      pending: function () {
        return summary() !== "saved";
      },
      isStopped: function () { return stopped; },
      /** What was last saved for the question (or loaded with the page). */
      savedValue: function (qid) { return record(qid).saved; },
      /** No more saves, no timers: the page closed. A save already on its way still finishes. */
      stop: function () {
        stopped = true;
        Object.keys(questions).forEach(function (qid) { clearTimer(questions[qid]); });
      },
    };
    return api;
  }

  /**
   * POST `body` as JSON and answer {status, data}; never throws on a status. A redirect (the
   * session ended and fetch followed it to the sign-in page) is answered as 401, so the autosave
   * shows "sign in again" instead of treating the login page as a saved answer.
   * `options`: fetch (default global fetch), csrf() (default rcj.csrf), keepalive.
   */
  function postJson(url, body, options) {
    options = options || {};
    const doFetch = options.fetch || function (u, init) { return root.fetch(u, init); };
    const csrf = options.csrf ? options.csrf() : root.rcj.csrf();
    return doFetch(url, {
      method: "POST",
      credentials: "same-origin",
      keepalive: !!options.keepalive,
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    }).then(function (res) {
      if (res.redirected) return { status: 401, data: {} };
      return res.json().catch(function () { return {}; }).then(function (data) {
        return { status: res.status, data: data, response: res };
      });
    });
  }

  const api = { createAutosave: createAutosave, postJson: postJson, sameValue: sameValue };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  root.Autosave = api;
})(typeof window !== "undefined" ? window : globalThis);
