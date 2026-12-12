/**
 * The team portal's document form (templates/portal/document.html).
 *
 * Every question saves on its own: `Autosave.createAutosave` (static/js/autosave.js) keeps one record per question (value,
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

  const Autosave = typeof module !== "undefined" && module.exports ? require("./autosave.js") : root.Autosave;
  const sameValue = Autosave.sameValue;

  function isBlank(value) {
    if (value === null || value === undefined) return true;
    if (Array.isArray(value)) return value.length === 0;
    // An image is an answer, as on the server (documents/submit.py, _clean_answer).
    if (/<img\b/i.test(String(value))) return false;
    return String(value).replace(/<[^>]*>/g, " ").trim() === "";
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
    const when = new Date(iso);
    return root.RCJLocalTime.clock(when) + " " + root.RCJLocalTime.zone(when);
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

  function wordCount(html) {
    return html.replace(/<[^>]*>/g, " ").trim().split(/\s+/).filter(Boolean).length;
  }

  // Characters of a text answer as the server counts them: the visible text, not the markup.
  function textLength(html) {
    return new DOMParser().parseFromString(html, "text/html").body.textContent.trim().length;
  }

  function widgetValue(card) {
    const type = card.dataset.type;
    if (type === "input") return card.querySelector("textarea").value;
    if (type === "url") return card.querySelector("input[type=url]").value.trim();
    if (type === "choice") {
      return Array.prototype.map.call(
        card.querySelectorAll("[data-widget=picker] input[name]:checked"), function (i) { return i.value; }
      );
    }
    const on = card.querySelector(".portal-chip.is-on");
    if (on) return on.dataset.value;
    // A longer choice is a single pick list ("—" is its blank row).
    const picked = card.querySelector("[data-widget=dropdown] input[type=radio]:checked");
    return picked ? picked.value : "";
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
      card.querySelector("[data-picklist]").picklist.set(keys);
      return;
    }
    card.querySelectorAll(".portal-chip").forEach(function (chip) {
      const on = chip.dataset.value === String(text);
      chip.classList.toggle("is-on", on);
      chip.setAttribute("aria-pressed", on ? "true" : "false");
    });
    const dropdown = card.querySelector("[data-widget=dropdown] [data-picklist]");
    if (dropdown) {
      if (dropdown.picklist) dropdown.picklist.set([String(text)]);
      else dropdown.querySelectorAll("input[type=radio]").forEach(function (b) { b.checked = b.value === String(text); });
    }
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
      const row = form.querySelector('[data-sections-select] input[value="block-' + blockId + '"]');
      const title = link && link.querySelector(".portal-outline-name");
      if (row && title) {
        row.closest("[data-pl-row]").querySelector("label").textContent =
          (complete ? "✓ " : "") + title.textContent.trim() + " (" + answered + "/" + inBlock.length + ")";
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
      else if (state === "auth") setStatus("failed", "⚠ Not saved: sign in again. Trying again shortly.");
      else if (state === "rejected") setStatus("failed", "⚠ Not saved: fix the answer marked below.");
      else setStatus("saved", lastSaved ? "✓ Saved " + lastSaved : "Changes are saved as you go.");
    }

    // Options are shown by their label, not their key.
    function optionLabels(card, value) {
      const labelOf = function (key) {
        const chip = card.querySelector('.portal-chip[data-value="' + key + '"]');
        if (chip) return chip.textContent.trim();
        const opt = card.querySelector('[data-widget=dropdown] input[value="' + key + '"]');
        if (opt) return opt.closest("[data-pl-row]").textContent.trim();
        const pick = card.querySelector('[data-widget=picker] input[name][value="' + key + '"]');
        const row = pick && pick.closest("[data-pl-row]");
        return row ? row.textContent.trim() : String(key);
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
      form.querySelectorAll("button[data-value], [data-widget=upload] button, .pl-clear, select, input:not([data-share])").forEach(function (el) { el.disabled = true; });
      form.querySelectorAll("textarea").forEach(function (area) { if (area._quill) area._quill.enable(false); });
      if (submitButton) submitButton.disabled = true;
      setStatus("failed", "⚠ " + message + " Your unsaved text stays on screen so you can copy it.");
    }

    const saver = Autosave.createAutosave({
      send: function (qid, value, base) {
        return Autosave.postJson(form.dataset.answerUrl, { question_id: qid, value: value, base_revision: base }, { keepalive: leaving });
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
        updateTotal();
        change(card, false);
      } else if (e.target.closest("[data-widget=dropdown]") && e.target.type !== "search") {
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

    // ---- pickers: "up to N" (the pick list has its own search and fires picklist:change once per pick)
    function limitPicks(picker) {
      const max = parseInt(picker.dataset.max, 10) || 1;
      const inputs = picker.querySelectorAll("input[name][type=checkbox]");
      const picked = picker.querySelectorAll("input[name]:checked").length;
      inputs.forEach(function (i) { i.disabled = !i.checked && picked >= max; });
      const hint = picker.querySelector("[data-picker-hint]");
      if (hint && inputs.length) hint.textContent = "Picked " + picked + " of " + max + ".";
    }
    form.querySelectorAll("[data-widget=picker]").forEach(limitPicks);
    form.addEventListener("picklist:change", function (e) {
      const card = e.target.closest("[data-question]");
      const picker = e.target.closest("[data-widget=picker]");
      if (!card || !picker || card.dataset.type !== "choice" || form.classList.contains("is-closed")) return;
      limitPicks(picker);
      change(card, true);
    });

    // ---- the document's character total (when it has a limit)
    function updateTotal() {
      const counter = form.querySelector("[data-total-count]");
      if (!counter) return;
      let n = 0;
      form.querySelectorAll("[data-question][data-type=input] textarea").forEach(function (area) {
        n += textLength(area.value);
      });
      counter.querySelector("[data-chars]").textContent = n;
      counter.classList.toggle("is-out", n > +counter.dataset.max);
    }

    // ---- word counts on load
    form.querySelectorAll("[data-word-count]").forEach(function (counter) {
      const area = counter.closest("[data-question]").querySelector("textarea");
      const n = wordCount(area.value);
      counter.querySelector("[data-words]").textContent = n;
      counter.classList.toggle("is-out", n > 0 && (n < +counter.dataset.min || n > +counter.dataset.max));
    });

    // ---- the autosave delay
    if (delaySelect) {
      delaySelect.addEventListener("change", function (e) {
        if (e.target.type !== "radio") return; // the delay is a pick list
        delay = parseInt(e.target.value, 10);
        Autosave.postJson(form.dataset.settingUrl, { seconds: delay }).then(function (res) {
          if (res.status < 200 || res.status >= 300) setStatus("failed", "⚠ Could not keep the autosave delay.");
        }, function () {
          setStatus("failed", "⚠ Could not keep the autosave delay.");
        });
      });
    }

    // ---- Sections pick list (phones): a pick jumps to the block and leaves the list on "Sections…"
    const sections = form.querySelector("[data-sections-select]");
    if (sections) {
      sections.addEventListener("change", function (e) {
        if (e.target.type !== "radio") return;
        const target = e.target.value && document.getElementById(e.target.value);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        const list = sections.querySelector("[data-picklist]");
        if (list && list.picklist) list.picklist.set([""]);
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
    return { flushAll: saver.flushAll, pending: saver.pending, uploading: uploading, close: closePage };
  }

  const api = {
    createNotes: createNotes, createCloser: createCloser, isBlank: isBlank,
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
