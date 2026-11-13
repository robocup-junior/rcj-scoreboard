/**
 * The team portal's document form (templates/portal/document.html).
 *
 * Every question saves on its own: `createAutosave` keeps one record per question (value,
 * revision, timer), sends only the questions that changed (`POST portal:answer`), and tells the
 * page how it went. Text waits for the person's autosave delay; buttons, dropdowns and pickers
 * save at once; any question also saves when it loses focus, and everything is flushed when the
 * page is hidden or left. A refused save (409: the deadline passed) stops autosave and makes the
 * page read-only; a save that replaced someone else's answer shows a note on that question.
 *
 * The DOM wiring at the bottom needs a page with `[data-portal-form]`; the rest has no DOM and
 * is what documents/tests/js/portal_form.cjs runs.
 */
(function (root) {
  "use strict";

  function sameValue(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }

  function isBlank(value) {
    if (value === null || value === undefined) return true;
    if (Array.isArray(value)) return value.length === 0;
    return String(value).replace(/<[^>]*>/g, " ").trim() === "";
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
        } else if (res.status === 409) {
          stopped = true;
          q.dirty = false;
          if (on.refused) on.refused((res.data && res.data.error) || "This document is closed.");
        } else if (res.status === 400) {
          // The server read the answer and said no: the person has to change it.
          q.failure = "rejected";
          q.rejected = sent;
          if (on.error) on.error(qid, (res.data && res.data.error) || "Could not save this answer.");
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

  /** The text of an answer's HTML (tags dropped, entities read), blocks kept apart by a space. */
  function plainText(value) {
    const html = String(value === null || value === undefined ? "" : value)
      .replace(/<\/(p|div|li|h[1-6]|blockquote)>|<br\s*\/?>/gi, " $&");
    let text;
    if (typeof DOMParser !== "undefined") {
      text = new DOMParser().parseFromString(html, "text/html").body.textContent;
    } else {
      text = html.replace(/<[^>]*>/g, "").replace(/&nbsp;/g, " ").replace(/&lt;/g, "<")
        .replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
    }
    return text.replace(/\s+/g, " ").trim();
  }

  function preview(value) {
    if (Array.isArray(value)) return value.length + " selected";
    const text = plainText(value);
    if (!text) return "(empty)";
    return text.length > 140 ? text.slice(0, 140) + "…" : text;
  }

  /** The copy box's text: "Title" then the answer, one blank line between questions. */
  function formatUnsaved(items) {
    return items.map(function (item) { return item.title + "\n" + item.text; }).join("\n\n");
  }

  /**
   * The page closing (the deadline passed, or the server refused a save): the unsaved answers are
   * read first, then autosave stops and the page goes read-only, then the copy box shows them.
   * options.collect() -> [{title, text}]; stop(); lock(); showCopy(text, count).
   */
  function createCloser(options) {
    let closed = false;
    return function () {
      if (closed) return;
      closed = true;
      const items = options.collect();
      options.stop();
      options.lock();
      options.showCopy(formatUnsaved(items), items.length);
    };
  }

  function clockTime(iso) {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  /**
   * The note under a question: "Changed by someone else" after a save that replaced another
   * editor's answer, or the server's reason for refusing an answer.
   * options.noteFor(qid) -> element (or null); options.doc; options.useTheirs(qid, value).
   */
  function createNotes(options) {
    const doc = options.doc;
    const format = options.formatTime || clockTime;

    function open(qid, kind) {
      const note = options.noteFor(qid);
      if (!note) return null;
      note.textContent = "";
      note.hidden = false;
      note.className = "portal-note alert " + kind;
      return note;
    }

    function button(label, handler) {
      const b = doc.createElement("button");
      b.type = "button";
      b.className = "btn btn-sm btn-outline-secondary";
      b.textContent = label;
      b.addEventListener("click", handler);
      return b;
    }

    return {
      conflict: function (qid, data) {
        const note = open(qid, "alert-warning");
        if (!note) return;
        const text = doc.createElement("span");
        text.setAttribute("data-conflict-text", "");
        const theirs = options.describe ? options.describe(qid, data.current) : preview(data.current);
        text.textContent = "Changed by someone else. Your save at " + format(data.saved_at) +
          " replaced their answer (" + theirs + "). ";
        note.appendChild(text);
        note.appendChild(button("Use theirs", function () {
          note.hidden = true;
          options.useTheirs(qid, data.current);
        }));
        note.appendChild(button("Keep mine", function () { note.hidden = true; }));
      },
      error: function (qid, message) {
        const note = open(qid, "alert-danger");
        if (note) note.textContent = message;
      },
      clear: function (qid) {
        const note = options.noteFor(qid);
        if (note) note.hidden = true;
      },
    };
  }

  // ---------------------------------------------------------------- the page

  function getCookie(name) {
    const m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  function wordCount(html) {
    return html.replace(/<[^>]*>/g, " ").trim().split(/\s+/).filter(Boolean).length;
  }

  function widgetValue(card) {
    const type = card.dataset.type;
    if (type === "input") return card.querySelector("textarea").value;
    if (type === "url") return card.querySelector("input[type=url]").value.trim();
    if (type === "choice") {
      return Array.prototype.map.call(
        card.querySelectorAll("[data-widget=picker] input:checked"), function (i) { return i.value; }
      );
    }
    const on = card.querySelector(".portal-chip.is-on");
    if (on) return on.dataset.value;
    const dropdown = card.querySelector("select[data-widget=dropdown]");
    return dropdown ? dropdown.value : "";
  }

  function setWidgetValue(card, value) {
    const type = card.dataset.type;
    const text = value === null || value === undefined ? "" : value;
    if (type === "input") {
      const area = card.querySelector("textarea");
      if (area._quill) area._quill.clipboard.dangerouslyPasteHTML(String(text));
      else area.value = text;
      area.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    if (type === "url") {
      const input = card.querySelector("input[type=url]");
      input.value = text;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }
    if (type === "choice") {
      const keys = Array.isArray(value) ? value : (text ? [text] : []);
      card.querySelectorAll("[data-widget=picker] input").forEach(function (i) {
        i.checked = keys.indexOf(i.value) !== -1;
      });
      card.querySelector("[data-widget=picker] input").dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    card.querySelectorAll(".portal-chip").forEach(function (chip) {
      const on = chip.dataset.value === String(text);
      chip.classList.toggle("is-on", on);
      chip.setAttribute("aria-pressed", on ? "true" : "false");
    });
    const dropdown = card.querySelector("select[data-widget=dropdown]");
    if (dropdown) dropdown.value = String(text);
    (card.querySelector(".portal-chip") || dropdown).dispatchEvent(new Event("change", { bubbles: true }));
  }

  function init(form) {
    const editable = form.dataset.editable === "1";
    const cards = Array.prototype.slice.call(form.querySelectorAll("[data-question]"));
    const byId = {};
    cards.forEach(function (card) { byId[card.dataset.questionId] = card; });
    const statusEl = form.querySelector("[data-save-status]");
    const delaySelect = form.querySelector("[data-autosave-delay]");
    const submitButton = form.querySelector("[data-submit-button]");
    let delay = parseInt(form.dataset.delay, 10) || 5;
    let leaving = false;
    let lastSaved = "";

    // ---- outline: ticks and counts
    function refreshBlock(blockId) {
      const inBlock = cards.filter(function (c) { return c.dataset.block === blockId; });
      const answered = inBlock.filter(function (c) { return c.dataset.answered === "1"; }).length;
      const complete = answered > 0 && inBlock.every(function (c) {
        return c.dataset.required !== "1" || c.dataset.answered === "1";
      });
      const link = form.querySelector('[data-outline-item="' + blockId + '"]');
      if (link) {
        link.classList.toggle("is-complete", complete);
        link.querySelector(".portal-tick").textContent = complete ? "✓" : "";
        const count = link.querySelector("[data-count]");
        if (count) count.textContent = answered + "/" + inBlock.length;
      }
      const option = form.querySelector('[data-sections-select] option[data-block="' + blockId + '"]');
      if (option) {
        option.textContent = (complete ? "✓ " : "") + option.dataset.title + " (" + answered + "/" + inBlock.length + ")";
      }
    }

    function setAnswered(card, answered) {
      card.dataset.answered = answered ? "1" : "0";
      refreshBlock(card.dataset.block);
    }

    // ---- save status
    function setStatus(kind, text) {
      if (!statusEl) return;
      statusEl.textContent = text;
      statusEl.className = "portal-save is-" + kind;
    }

    function onState(state) {
      if (state === "saving") setStatus("saving", "Saving…");
      else if (state === "pending") setStatus("pending", "Unsaved changes…");
      else if (state === "failed") setStatus("failed", "⚠ Not saved. Check your connection; trying again shortly.");
      else if (state === "auth") setStatus("failed", "⚠ Not saved: reload the page or sign in again. Trying again shortly.");
      else if (state === "rejected") setStatus("failed", "⚠ Not saved: fix the answer marked below.");
      else setStatus("saved", lastSaved ? "✓ Saved " + lastSaved : "Changes are saved as you go.");
    }

    // Options are shown by their label, not their key.
    function optionLabels(card, value) {
      const labelOf = function (key) {
        const chip = card.querySelector('.portal-chip[data-value="' + key + '"]');
        if (chip) return chip.textContent.trim();
        const opt = card.querySelector('select[data-widget=dropdown] option[value="' + key + '"]');
        if (opt) return opt.textContent.trim();
        const pick = card.querySelector('[data-widget=picker] input[value="' + key + '"]');
        return pick ? pick.parentNode.textContent.trim() : String(key);
      };
      return (Array.isArray(value) ? value : [value]).map(labelOf).join(", ");
    }

    // ---- notes
    const notes = createNotes({
      doc: document,
      noteFor: function (qid) { return byId[qid] && byId[qid].querySelector("[data-note]"); },
      describe: function (qid, value) {
        const card = byId[qid];
        if (value === null || value === undefined || value === "") return "(empty)";
        if (card.dataset.type === "input" || card.dataset.type === "url") return preview(value);
        return optionLabels(card, value);
      },
      useTheirs: function (qid, value) {
        // Setting the widget fires its own change event, which saves it.
        setWidgetValue(byId[qid], value);
      },
    });

    function lock(message) {
      form.classList.add("is-closed");
      form.querySelectorAll("button[data-value], [data-widget=upload] button, select, input:not([data-share])").forEach(function (el) { el.disabled = true; });
      form.querySelectorAll("textarea").forEach(function (area) { if (area._quill) area._quill.enable(false); });
      if (submitButton) submitButton.disabled = true;
      setStatus("failed", "⚠ " + message + " Your unsaved text stays on screen so you can copy it.");
    }

    const saver = createAutosave({
      send: function (qid, value, base) {
        return fetch(form.dataset.answerUrl, {
          method: "POST",
          credentials: "same-origin",
          keepalive: leaving,
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRFToken": getCookie("csrftoken"),
          },
          body: JSON.stringify({ question_id: qid, value: value, base_revision: base }),
        }).then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            return { status: res.status, data: data };
          });
        });
      },
      getDelay: function () { return delay; },
      setTimer: function (fn, ms) { return setTimeout(fn, ms); },
      clearTimer: function (id) { clearTimeout(id); },
      on: {
        state: onState,
        saved: function (qid, data) {
          lastSaved = clockTime(data.saved_at);
          byId[qid].dataset.revision = data.revision;
          setAnswered(byId[qid], !isBlank(widgetValue(byId[qid])));
          form.dispatchEvent(new CustomEvent("portal:draft-saved"));
        },
        conflict: function (qid, data) { notes.conflict(qid, data); },
        error: function (qid, message) { notes.error(qid, message); },
        refused: closePage,
      },
    });

    // The answers on screen the server does not have: what the copy box keeps.
    function unsavedAnswers() {
      const items = [];
      cards.forEach(function (card) {
        if (card.querySelector("[data-widget=upload]")) return; // a file is stored when it is uploaded
        const value = widgetValue(card);
        if (sameValue(value, saver.savedValue(card.dataset.questionId))) return;
        if (isBlank(value)) return;
        const type = card.dataset.type;
        items.push({
          title: card.querySelector(".form-label").textContent.replace(/\s*\*\s*$/, "").trim(),
          text: type === "input" ? plainText(value) : type === "url" ? String(value) : optionLabels(card, value),
        });
      });
      return items;
    }

    let closeMessage = "This document is closed.";
    const closer = createCloser({
      collect: unsavedAnswers,
      stop: function () { saver.stop(); },
      lock: function () { lock(closeMessage); },
      showCopy: function (text) {
        const box = form.querySelector("[data-copy-box]");
        if (!box || !text) return;
        const area = document.createElement("textarea");
        area.className = "form-control";
        area.rows = 8;
        area.readOnly = true;
        area.value = text;
        area.setAttribute("aria-label", "Answers that were not saved");
        box.querySelector("[data-copy-slot]").replaceChildren(area);
        box.hidden = false;
        box.scrollIntoView({ block: "center" });
        area.focus({ preventScroll: true });
        area.select();
      },
    });
    function closePage(message) {
      if (message) closeMessage = message;
      closer();
    }
    if (!editable) {
      refreshAllBlocks();
      return { flushAll: function () { return Promise.resolve(); }, pending: function () { return false; }, close: function () {} };
    }

    function refreshAllBlocks() {
      const seen = {};
      cards.forEach(function (c) { seen[c.dataset.block] = true; });
      Object.keys(seen).forEach(refreshBlock);
    }

    cards.forEach(function (card) {
      if (card.querySelector("[data-widget=upload]")) return; // saved by portal_upload.js
      saver.init(card.dataset.questionId, widgetValue(card), card.dataset.revision);
    });

    function change(card, immediate) {
      notes.clear(card.dataset.questionId);
      saver.change(card.dataset.questionId, widgetValue(card), immediate);
    }

    // ---- events
    form.addEventListener("input", function (e) {
      const card = e.target.closest("[data-question]");
      if (!card) return;
      if (card.dataset.type === "url") {
        const link = card.querySelector("[data-open-link]");
        const value = e.target.value.trim();
        link.hidden = !value;
        if (value) link.href = value;
        change(card, false);
      }
    });

    form.addEventListener("change", function (e) {
      const card = e.target.closest("[data-question]");
      if (!card) return;
      const type = card.dataset.type;
      if (type === "input" && e.target.tagName === "TEXTAREA") {
        const counter = card.querySelector("[data-word-count]");
        if (counter) {
          const n = wordCount(e.target.value);
          counter.querySelector("[data-words]").textContent = n;
          counter.classList.toggle("is-out", n > 0 && (n < +counter.dataset.min || n > +counter.dataset.max));
        }
        change(card, false);
      } else if (type === "choice" && e.target.closest("[data-widget=picker]")) {
        limitPicks(e.target.closest("[data-widget=picker]"));
        change(card, true);
      } else if (e.target.matches("select[data-widget=dropdown]")) {
        change(card, true);
      } else if (e.target.classList && e.target.classList.contains("portal-chip")) {
        change(card, true);
      }
    });

    form.addEventListener("click", function (e) {
      const chip = e.target.closest(".portal-chip");
      if (!chip) return;
      const card = chip.closest("[data-question]");
      const wasOn = chip.classList.contains("is-on");
      card.querySelectorAll(".portal-chip").forEach(function (other) {
        other.classList.remove("is-on");
        other.setAttribute("aria-pressed", "false");
      });
      if (!wasOn) {
        chip.classList.add("is-on");
        chip.setAttribute("aria-pressed", "true");
      }
      change(card, true);
    });

    form.addEventListener("focusout", function (e) {
      const card = e.target.closest && e.target.closest("[data-question]");
      if (card) saver.flush(card.dataset.questionId);
    });

    form.addEventListener("portal:answered", function (e) {
      const card = e.target.closest("[data-question]");
      if (card) setAnswered(card, e.detail.answered);
    });

    // ---- pickers: search, "up to N"
    function limitPicks(picker) {
      const max = parseInt(picker.dataset.max, 10) || 1;
      const inputs = picker.querySelectorAll("input[type=checkbox]");
      const picked = picker.querySelectorAll("input:checked").length;
      inputs.forEach(function (i) { i.disabled = !i.checked && picked >= max; });
      const hint = picker.querySelector("[data-picker-hint]");
      if (hint && inputs.length) hint.textContent = "Picked " + picked + " of " + max + ".";
    }
    form.querySelectorAll("[data-widget=picker]").forEach(limitPicks);
    form.querySelectorAll("[data-picker-search]").forEach(function (box) {
      box.addEventListener("input", function () {
        const needle = box.value.trim().toLowerCase();
        box.closest("[data-widget=picker]").querySelectorAll("li").forEach(function (li) {
          li.hidden = needle !== "" && li.dataset.search.indexOf(needle) === -1;
        });
      });
    });

    // ---- word counts on load
    form.querySelectorAll("[data-word-count]").forEach(function (counter) {
      const area = counter.closest("[data-question]").querySelector("textarea");
      const n = wordCount(area.value);
      counter.querySelector("[data-words]").textContent = n;
      counter.classList.toggle("is-out", n > 0 && (n < +counter.dataset.min || n > +counter.dataset.max));
    });

    // ---- the autosave delay
    if (delaySelect) {
      delaySelect.addEventListener("change", function () {
        delay = parseInt(delaySelect.value, 10);
        fetch(form.dataset.settingUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
            "X-CSRFToken": getCookie("csrftoken"),
          },
          body: JSON.stringify({ seconds: delay }),
        }).then(function (res) {
          if (!res.ok) setStatus("failed", "⚠ Could not keep the autosave delay.");
        }, function () {
          setStatus("failed", "⚠ Could not keep the autosave delay.");
        });
      });
    }

    // ---- Sections dropdown (phones)
    const sections = form.querySelector("[data-sections-select]");
    if (sections) {
      sections.addEventListener("change", function () {
        const target = sections.value && document.getElementById(sections.value);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        sections.value = "";
      });
    }

    // ---- leaving
    function uploading() {
      return form.querySelector("[data-uploading]") !== null;
    }
    document.addEventListener("visibilitychange", function () {
      // Hidden: any save from now on, also one chained after a running save, may outlive the page.
      leaving = document.visibilityState === "hidden";
      if (leaving) saver.flushAll();
    });
    window.addEventListener("pagehide", function () {
      leaving = true;
      saver.flushAll();
    });
    window.addEventListener("beforeunload", function (e) {
      if (saver.pending() || uploading()) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    refreshAllBlocks();
    return { flushAll: saver.flushAll, pending: saver.pending, close: closePage };
  }

  const api = {
    createAutosave: createAutosave, createNotes: createNotes, createCloser: createCloser,
    formatUnsaved: formatUnsaved, plainText: plainText, preview: preview, init: init,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  root.PortalForm = api;
  const form = document.querySelector("[data-portal-form]");
  if (form) {
    const start = function () { root.portalForm = init(form); };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
    else start();
  }
})(typeof window !== "undefined" ? window : globalThis);
