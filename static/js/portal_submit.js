/**
 * Submit, Share and the deadline warnings of the team portal's document page
 * (templates/portal/document.html), next to portal_form.js, which saves the answers.
 *
 * Submit opens the shared rcj dialog: the required questions still missing (the server's list,
 * Submit disabled) or "Reviewers see this version once you submit." with when it can still be
 * changed and the Share tick. The Share switch in the bar sets `Submission.public` at any time.
 * While the page is open it counts down to the deadline from the server's clock: a banner at 15,
 * 10, 5 and 2 minutes, and with "Closed at the deadline" the page goes read-only at the deadline.
 *
 * The functions above `init` have no DOM and are what documents/tests/js/portal_submit.cjs runs.
 */
(function (root) {
  "use strict";

  if (typeof module !== "undefined" && module.exports) require("./i18n.js");

  const TIERS = [15, 10, 5, 2]; // minutes before the deadline, longest first
  const MAX_TIMER = 2147483647; // setTimeout's limit; a deadline further away is not counted down
  const SHARE_LABEL = pgettext("consent", "Share this hand-in with the other teams of the tournament");

  /**
   * The banner text at `minutes` before the deadline. o: {minutes, unsubmitted, deadline (text),
   * acceptLate, penalty}.
   */
  function warningText(o) {
    const left = interpolate(
      ngettext("%(n)s minute left.", "%(n)s minutes left.", o.minutes), { n: o.minutes }, true) + " ";
    if (o.acceptLate) {
      return left + (o.penalty
        ? interpolate(
          gettext("After the deadline you can still submit, marked late, with a %(penalty)s penalty."),
          { penalty: o.penalty + "%" }, true)
        : gettext("After the deadline you can still submit, marked late."));
    }
    if (o.unsubmitted) {
      return left + interpolate(
        gettext("Only submitted answers count: press Submit before %(deadline)s."), { deadline: o.deadline }, true);
    }
    return left + gettext("Your submitted version counts; changes after the deadline are not kept.");
  }

  /** When the hand-in can still be changed, for the Submit dialog; `o` as for submitDialog. */
  function deadlineSentence(o) {
    const values = { deadline: o.deadline, penalty: o.penalty + "%" };
    let text;
    if (!o.deadline) {
      text = gettext("You can change it and submit again at any time.");
    } else if (o.policy !== "accept_late") {
      text = o.late
        ? gettext("The deadline passed on %(deadline)s.")
        : gettext("You can still change it until %(deadline)s.");
    } else if (o.late) {
      text = o.penalty
        ? gettext("The deadline passed on %(deadline)s. Your hand-in is still accepted, marked late, with a %(penalty)s penalty.")
        : gettext("The deadline passed on %(deadline)s. Your hand-in is still accepted, marked late.");
    } else {
      text = o.penalty
        ? gettext("You can still change it until %(deadline)s. After that a hand-in is still accepted, marked late, with a %(penalty)s penalty.")
        : gettext("You can still change it until %(deadline)s. After that a hand-in is still accepted, marked late.");
    }
    return interpolate(text, values, true);
  }

  /**
   * Calls onTier(minutes) when 15, 10, 5 and 2 minutes are left (at once, for the shortest one
   * that already applies, when the page opens inside a tier) and onDeadline() at the deadline.
   * The clock is the server's: `serverNowMs` was true when the page was made, `now()` is the
   * browser's clock then and later, so a wrong browser clock changes nothing.
   * o: {deadlineMs, serverNowMs, now, setTimer, clearTimer, onTier, onDeadline}.
   */
  function createDeadlineWatch(o) {
    const offset = o.serverNowMs - o.now();
    let timers = [];
    let started = false;
    let ended = false;
    let shown = null;

    function showTier(m) {
      if (m === shown) return;
      shown = m;
      o.onTier(m);
    }

    // Plans from the clock as it is now, so it also repairs a sleep or a throttled background tab.
    function plan() {
      timers.forEach(function (t) { o.clearTimer(t); });
      timers = [];
      if (ended) return;
      const left = o.deadlineMs - (o.now() + offset);
      if (left <= 0) {
        if (started) {
          ended = true;
          o.onDeadline();
        }
        return;
      }
      started = true;
      const applying = TIERS.filter(function (m) { return left <= m * 60000; });
      if (applying.length) showTier(applying[applying.length - 1]);
      TIERS.forEach(function (m) {
        const wait = left - m * 60000;
        if (wait > 0 && wait <= MAX_TIMER) timers.push(o.setTimer(function () { showTier(m); }, wait));
      });
      if (left <= MAX_TIMER) timers.push(o.setTimer(plan, left));
    }
    plan();
    return {
      stop: function () { ended = true; timers.forEach(function (t) { o.clearTimer(t); }); },
      resync: plan,
    };
  }

  /**
   * What the Submit dialog says. o: {name, missing: [{title, block_title}], changed (a version
   * exists and the draft differs), deadline (text, "" without one), policy ("closed" |
   * "accept_late"), penalty, late (the deadline has passed), share}.
   * -> {title, body, lines, action, cancel, blocked, ticks}
   */
  function submitDialog(o) {
    const ticks = [{ key: "share", label: SHARE_LABEL }];
    if (o.missing.length) {
      return {
        title: gettext("Required answers are missing"),
        body: [
          interpolate(ngettext(
            "%(n)s required question has no answer yet. Answer it, then submit.",
            "%(n)s required questions have no answer yet. Answer them, then submit.",
            o.missing.length), { n: o.missing.length }, true),
        ],
        lines: o.missing.map(function (m) { return m.title + (m.block_title ? " (" + m.block_title + ")" : ""); }),
        action: o.changed ? gettext("Submit changes") : gettext("Submit"),
        cancel: gettext("Keep editing"),
        blocked: true,
        ticks: [],
      };
    }
    return {
      title: interpolate(
        o.changed ? gettext("Submit changes to %(name)s?") : gettext("Submit %(name)s?"), { name: o.name }, true),
      body: [gettext("Reviewers see this version once you submit."), deadlineSentence(o)],
      lines: [],
      action: o.changed ? gettext("Submit changes") : gettext("Submit"),
      cancel: gettext("Keep editing"),
      blocked: false,
      ticks: ticks,
    };
  }

  // ---------------------------------------------------------------- the page

  function post(url, body) {
    return root.Autosave.postJson(url, body);
  }

  const SIGN_IN = gettext("Your session ended, so nothing was changed. Sign in again, then try again; your answers on this page are kept.");

  function init(form) {
    const editable = form.dataset.editable === "1";
    const button = form.querySelector("[data-submit-button]");
    const note = form.querySelector("[data-submitted-note]");
    const share = form.querySelector("[data-share]");
    const shareNote = form.querySelector("[data-share-note]");
    const banner = form.querySelector("[data-deadline-banner]");
    const acceptLate = form.dataset.latePolicy === "accept_late";
    const penalty = parseInt(form.dataset.penalty, 10) || 0;
    const deadlineMs = form.dataset.deadline ? Date.parse(form.dataset.deadline) : NaN;
    const serverNowMs = Date.parse(form.dataset.serverNow);
    let submittedAt = form.dataset.submittedAt;
    let changed = form.dataset.status === "changed";
    let busy = false;
    let tier = null;

    const portalForm = function () { return root.portalForm; };
    const ARCHIVED = gettext("The tournament is archived.");
    const unsubmitted = function () { return !submittedAt || changed; };
    const serverNow = function () { return Date.now() + (serverNowMs - loadedAt); };
    const loadedAt = Date.now();
    // "Fri 7 Nov 23:59 AoE · Sat 8 Nov 12:59 your time" reads "Fri 7 Nov 23:59 AoE (Sat 8 Nov 12:59 your time)".
    const deadlineText = function () {
      const span = form.querySelector(".portal-form-intro .deadline");
      const text = span ? span.textContent.trim() : root.RCJLocalTime.whenText(deadlineMs);
      return text.replace(/ · (.*)$/, " ($1)");
    };
    const isLate = function () { return !isNaN(deadlineMs) && deadlineMs < serverNow(); };

    // ---- the button and the line beside it
    function refresh() {
      if (note) {
        note.textContent = !submittedAt ? "" : interpolate(
          changed ? gettext("Submitted %(when)s · changes not submitted") : gettext("Submitted %(when)s"),
          { when: root.RCJLocalTime.whenText(submittedAt) }, true);
      }
      if (!button) return;
      if (!submittedAt) button.textContent = gettext("Submit…");
      else if (changed) button.textContent = gettext("Submit changes…");
      else button.textContent = gettext("Submitted ✓");
      // Not disabled while the dialog is open: the dialog returns focus to this button.
      button.disabled = !editable || form.classList.contains("is-closed") || (!!submittedAt && !changed);
      renderBanner();
    }

    function markChanged() {
      if (submittedAt && !changed) {
        changed = true;
        refresh();
      }
    }
    form.addEventListener("portal:draft-saved", markChanged);
    form.addEventListener("portal:answered", markChanged);

    // ---- deadline warnings
    function renderBanner() {
      if (!banner || tier === null) return;
      banner.hidden = false;
      banner.classList.toggle("is-red", tier <= 5);
      banner.textContent = warningText({
        minutes: tier, unsubmitted: unsubmitted(), deadline: deadlineText(),
        acceptLate: acceptLate, penalty: penalty,
      });
    }

    let watch = null;
    if (editable && !isNaN(deadlineMs) && banner) {
      watch = createDeadlineWatch({
        deadlineMs: deadlineMs,
        serverNowMs: serverNowMs,
        now: function () { return Date.now(); },
        setTimer: function (fn, ms) { return setTimeout(fn, ms); },
        clearTimer: function (id) { clearTimeout(id); },
        onTier: function (minutes) { tier = minutes; renderBanner(); },
        onDeadline: function () {
          tier = null;
          banner.hidden = false;
          banner.classList.add("is-red");
          if (form.dataset.closesAtDeadline === "1") {
            banner.textContent = gettext("The deadline has passed. This document is now read-only.");
            if (portalForm()) portalForm().close(gettext("The deadline has passed."));
            refresh();
          } else if (acceptLate) {
            banner.textContent = penalty
              ? interpolate(
                gettext("The deadline has passed. You can still submit, marked late, with a %(penalty)s penalty."),
                { penalty: penalty + "%" }, true)
              : gettext("The deadline has passed. You can still submit, marked late.");
          } else {
            banner.hidden = true;
          }
        },
      });
      document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "visible") watch.resync();
      });
    }

    // ---- Share
    if (share) {
      share.addEventListener("change", function () {
        const wanted = share.checked;
        share.disabled = true;
        shareNote.hidden = true;
        post(form.dataset.shareUrl, { public: wanted }).then(function (res) {
          if (res.status === 401) throw new Error(gettext("Not changed: sign in again."));
          if (res.status !== 200) throw new Error((res.data && res.data.error) || gettext("Could not change sharing."));
          share.checked = res.data.public;
        }).catch(function (err) {
          share.checked = !wanted;
          const offline = err.message === "Failed to fetch"; // not translated: the browser's words
          shareNote.textContent = offline ? gettext("Could not change sharing: no connection.") : err.message;
          shareNote.hidden = false;
        }).then(function () {
          share.disabled = false;
        });
      });
    }

    // ---- Submit
    function info(message) {
      return root.rcj.dialog.info({ title: gettext("Not submitted"), body: message });
    }

    // Each missing question in the list becomes a link that closes the dialog and goes to it.
    function linkMissing(missing) {
      const open = root.rcj.dialog.current;
      if (!open) return;
      open.node.querySelectorAll('[data-rcj="lines"] li').forEach(function (li, i) {
        const card = form.querySelector('[data-question-id="' + missing[i].question_id + '"]');
        if (!card) return;
        const link = document.createElement("a");
        link.href = "#";
        link.textContent = li.textContent;
        link.addEventListener("click", function (e) {
          e.preventDefault();
          open.finish({ ok: false, ticks: {}, value: null, suppress: [] });
          card.scrollIntoView({ behavior: "smooth", block: "center" });
          const field = card.querySelector("input, select, textarea, .ql-editor, button");
          if (field && field.focus) field.focus({ preventScroll: true });
        });
        li.textContent = "";
        li.appendChild(link);
      });
    }

    async function openSubmit() {
      if (busy || !root.rcj || !root.rcj.dialog) return;
      busy = true;
      refresh();
      try {
        if (portalForm().uploading()) {
          // Submit keeps the files stored now: a replacement still uploading would be left out.
          await info(gettext("A file or image is still uploading. Wait until it finishes, then submit."));
          return;
        }
        await portalForm().flushAll();
        if (portalForm().pending()) {
          await info(gettext("Some answers are not saved yet. Check your connection and the answers marked below, then try again."));
          return;
        }
        for (;;) {
          const check = await post(form.dataset.submitUrl, { check: true });
          if (check.status === 409) {
            portalForm().close(check.data.error);
            await info(check.data.error);
            return;
          }
          if (check.status === 423) {
            portalForm().close(ARCHIVED);
            await info(ARCHIVED);
            return;
          }
          if (check.status === 401) {
            await info(SIGN_IN);
            return;
          }
          if (check.status !== 200) {
            await info((check.data && check.data.error) || gettext("Could not check your answers. Try again."));
            return;
          }
          const missing = check.data.missing;
          const ui = submitDialog({
            name: form.dataset.name, missing: missing, changed: !!submittedAt && changed,
            deadline: form.dataset.deadline ? deadlineText() : "", policy: form.dataset.latePolicy,
            penalty: penalty, late: isLate(),
          });
          const ask = root.rcj.dialog.ask({
            title: ui.title, body: ui.body, lines: ui.lines, action: ui.action, cancel: ui.cancel,
            ticks: ui.ticks, tone: ui.blocked ? "red" : undefined,
            modal: true, actionDisabled: ui.blocked,
          });
          const open = root.rcj.dialog.current;
          if (open) {
            const tick = open.node.querySelector(".rcj-tick input");
            if (tick) tick.checked = share ? share.checked : false;
          }
          if (ui.blocked) linkMissing(missing);
          const answer = await ask;
          if (!answer.ok) return;

          const res = await post(form.dataset.submitUrl, { share: !!answer.ticks.share });
          if (res.status === 200) {
            submittedAt = res.data.submitted_at;
            changed = false;
            if (share) share.checked = !!answer.ticks.share;
            busy = false;
            refresh();
            if (button.disabled) { // the button just went off: focus moves on, never to the body
              if (share && !share.disabled) share.focus();
              else if (note) { note.tabIndex = -1; note.focus(); }
            }
            return;
          }
          if (res.status === 401) {
            await info(SIGN_IN);
            return;
          }
          if (res.status === 400 && res.data.missing) continue; // an answer went missing meanwhile
          if (res.status === 409) portalForm().close(res.data.error);
          if (res.status === 423) {
            portalForm().close(ARCHIVED);
            await info(ARCHIVED);
            return;
          }
          await info((res.data && res.data.error) || gettext("Could not submit. Try again."));
          return;
        }
      } catch (err) {
        console.error(err);
        await info(gettext("Something went wrong. Your answers are kept; try again."));
      } finally {
        busy = false;
        refresh();
      }
    }

    if (button && editable) button.addEventListener("click", openSubmit);
    refresh();
    return { openSubmit: openSubmit };
  }

  const api = {
    warningText: warningText, createDeadlineWatch: createDeadlineWatch, submitDialog: submitDialog,
    init: init,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  const form = document.querySelector("[data-portal-form]");
  if (form) {
    const start = function () { init(form); };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
    else start();
  }
})(typeof window !== "undefined" ? window : globalThis);
