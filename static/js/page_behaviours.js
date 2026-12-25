// The small behaviours every page has, each switched on by markup alone. Listeners hang on the
// document, so a part swapped in later (rcj.swap) works too.

// ---- the scroll position after a save ------------------------------------------------------
// A form that reloads its page comes back where it was sent from: per path, for one arrival. Not
// when the page shows an error summary, which takes the focus.
(function () {
  "use strict";
  function key(url) { return "rcj-scroll:" + new URL(url || location.href, location.href).pathname; }
  // Keep the position for the next arrival at `url` (this page's when left out).
  rcj.keepScroll = function (url) {
    try { sessionStorage.setItem(key(url), JSON.stringify([scrollX, scrollY])); } catch (e) { /* storage blocked */ }
  };
  document.addEventListener("submit", function (event) { if (!event.defaultPrevented) rcj.keepScroll(); });
  window.addEventListener("pageshow", function () {
    try {
      var value = sessionStorage.getItem(key());
      if (!value) return;
      sessionStorage.removeItem(key());
      if (document.querySelector("[data-error-summary]")) return;
      var xy = JSON.parse(value);
      requestAnimationFrame(function () { scrollTo(xy[0], xy[1]); });
    } catch (e) { /* storage blocked */ }
  });
})();

// ---- <tr data-href>: the whole row is a link -----------------------------------------------
// The row's real <a> stays the keyboard and no-JS path; controls in the row keep their clicks, and
// a modifier or middle click opens a new tab.
(function () {
  "use strict";
  var INTERACTIVE = "a, button, input, select, textarea, label, [role='button']";

  function follow(event, newTab) {
    if (event.target.closest(INTERACTIVE)) return;
    var row = event.target.closest("tr[data-href]");
    if (!row) return;
    event.preventDefault();
    if (newTab) window.open(row.dataset.href, "_blank", "noopener");
    else window.location.assign(row.dataset.href);
  }
  document.addEventListener("click", function (event) {
    if (!event.defaultPrevented && event.button === 0) follow(event, event.metaKey || event.ctrlKey || event.shiftKey);
  });
  document.addEventListener("auxclick", function (event) {
    if (event.button === 1) follow(event, true);
  });
})();

// ---- [data-copy-target="<field id>"], [data-copy-text]: copy to the clipboard ---------------
(function () {
  "use strict";
  const clipboard = window.isSecureContext && navigator.clipboard;
  const feedback = new WeakMap();

  function showFeedback(button, message) {
    const previous = feedback.get(button);
    const label = previous?.label ?? button.textContent;
    clearTimeout(previous?.timer);
    button.textContent = message;
    const timer = setTimeout(() => {
      button.textContent = label;
      feedback.delete(button);
    }, 2000);
    feedback.set(button, { label, timer });
  }

  if (clipboard) {
    for (const button of document.querySelectorAll("[data-copy-target]")) {
      if (document.getElementById(button.dataset.copyTarget)) button.hidden = false;
    }
  }
  document.addEventListener("click", async (event) => {
    const button = event.target.closest?.("[data-copy-target], [data-copy-text]");
    if (!button) return;
    if (!clipboard) {
      showFeedback(button, "Copy unavailable");
      return;
    }
    const target = button.dataset.copyTarget;
    const field = target ? document.getElementById(target) : null;
    const value = field?.value ?? button.dataset.copyText;
    if (value === undefined) return;
    try {
      await clipboard.writeText(value);
    } catch {
      field?.focus();
      field?.select();
      showFeedback(button, "Couldn't copy");
      return;
    }
    showFeedback(button, "Copied");
  });
})();

// ---- the "Not saved" summary (templates/_error_summary.html) takes the focus ----------------
// So the page scrolls to it and a screen reader says it.
(function () {
  "use strict";
  var summary = document.querySelector("[data-error-summary]");
  if (summary) summary.focus();
})();

// ---- <details data-popover>: a small menu ---------------------------------------------------
// It closes on Escape (focus goes back to its summary) and when a click or the focus lands outside.
(function () {
  "use strict";
  var OPEN = "details[data-popover][open]";

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    var open = document.querySelector(OPEN + ":focus-within") || document.querySelector(OPEN);
    if (!open) return;
    open.open = false;
    var summary = open.querySelector("summary");
    if (summary) summary.focus();
  });
  function closeOutside(event) {
    document.querySelectorAll(OPEN).forEach(function (details) {
      if (!details.contains(event.target)) details.open = false;
    });
  }
  document.addEventListener("click", closeOutside);
  document.addEventListener("focusin", closeOutside);
})();

// ---- <details data-remember-key="id">: a card stays as the person left it --------------------
// {% card remember=True id=… %} renders it. A card never touched keeps the state the server gave it.
(function () {
  "use strict";
  var CARD = "details[data-remember-key]";
  function key(card) { return rcj.local.key("card", card.dataset.rememberKey); }

  // Only the person's own clicks (Enter and Space click the summary too) are kept: `toggle` also
  // fires when a card is parsed or restored.
  document.addEventListener("click", function (event) {
    var summary = event.target.closest && event.target.closest("summary");
    var card = summary && summary.parentElement;
    if (!card || !card.matches(CARD)) return;
    // The browser flips `open` after this handler.
    setTimeout(function () { rcj.local.set(key(card), card.open ? "open" : "closed"); }, 0);
  });
  rcj.onContent(function (part) {
    part.querySelectorAll(CARD).forEach(function (card) {
      var saved = rcj.local.get(key(card));
      if (saved) card.open = saved === "open";
    });
  });
})();

// ---- form[data-confirm]: ask before it is sent -----------------------------------------------
//   <form data-confirm="Delete the draft?" data-confirm-label="Delete the draft" data-confirm-danger>
// data-confirm-danger makes the action red. A button can ask on its own (data-confirm-button,
// data-confirm-label, data-confirm-danger). Without JavaScript the form is sent directly.
(function () {
  "use strict";
  var approved = new WeakSet();

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (approved.delete(form)) return;
    var button = event.submitter;
    var own = button && button.hasAttribute("data-confirm-button");
    var source = own ? button : form.closest("form[data-confirm]");
    if (!source) return;
    event.preventDefault();
    rcj.dialog.confirm({
      body: source.getAttribute(own ? "data-confirm-button" : "data-confirm"),
      action: source.getAttribute("data-confirm-label"),
      danger: source.hasAttribute("data-confirm-danger"),
      anchor: button || form,
    }).then(function (ok) {
      if (!ok) return;
      approved.add(form);
      form.requestSubmit(button);
    });
  }, true); // Before the bubbling handlers that send a form themselves (rcj.form).
})();

// ---- form[data-auto-submit]: a filter applies itself -----------------------------------------
// When a select, a checkbox, a radio or a field marked data-submit-on-change changes. With
// data-auto-submit="live" also when a date changes, and a search or text box ~300 ms after the last
// keystroke (at once on Enter). A pick list applies itself (picklist.js). All end in
// form.requestSubmit(); tab_swap.js catches that submit and updates the page in place. The fallback
// button is hidden only here, so a browser without JavaScript keeps a way to submit.
(function () {
  "use strict";

  function typed(box) {
    return box.tagName === "INPUT" && (box.type === "search" || box.type === "text");
  }

  function setup(form) {
    if (form.dataset.autoSubmitReady) return;
    form.dataset.autoSubmitReady = "1";
    var live = form.getAttribute("data-auto-submit") === "live";
    var timer = null;
    function submit() {
      clearTimeout(timer);
      form.requestSubmit();
    }
    var CHANGED = 'select, input[type="checkbox"], input[type="radio"]' + (live ? ', input[type="date"]' : "") + ", [data-submit-on-change]";
    form.addEventListener("change", function (event) {
      if (event.target.closest("[data-pl-popover]")) return;
      if (event.target.matches(CHANGED)) submit();
    });
    form.querySelectorAll("[data-auto-submit-fallback]").forEach(function (button) {
      button.hidden = true;
    });
    if (!live) return;
    form.addEventListener("input", function (event) {
      var box = event.target;
      if (!typed(box) || box.closest("[data-pl-popover]")) return;
      clearTimeout(timer);
      timer = setTimeout(submit, 300);
    });
    form.addEventListener("keydown", function (event) {
      var box = event.target;
      if (event.key === "Enter" && typed(box) && !box.closest("[data-pl-popover]")) {
        event.preventDefault();
        submit();
      }
    });
  }
  rcj.onContent(function () { document.querySelectorAll("form[data-auto-submit]").forEach(setup); });
})();

// ---- button[data-submit-once]: a second click cannot send the form again ---------------------
// Disabled in the next tick: a disabled submitter would drop its own name, value and formaction.
document.addEventListener("submit", function (event) {
  var button = event.submitter;
  if (!button || !button.hasAttribute("data-submit-once")) return;
  setTimeout(function () { button.disabled = true; }, 0);
});

// ---- [data-open-dialog="<id>"] opens that <dialog>, [data-close-dialog] in a dialog closes it ----
document.addEventListener("click", function (event) {
  var opener = event.target.closest("[data-open-dialog]");
  if (opener) {
    event.preventDefault();
    document.getElementById(opener.dataset.openDialog).showModal();
  }
  var closer = event.target.closest("dialog [data-close-dialog]");
  if (closer) closer.closest("dialog").close();
});

// ---- [data-reveal-when="<field name>"] data-reveal-value="<value> <value>": show a box for a choice ----
// The box shows while one of the values is picked or ticked in that field; an empty data-reveal-value
// is "nothing, or the blank row". data-reveal-disable: the inputs of the hidden box are turned off, so
// they are not sent; one that was off before stays off. A page that wants the box visible without
// JavaScript renders it without `hidden`.
(function () {
  "use strict";

  function sync() {
    document.querySelectorAll("[data-reveal-when]").forEach(function (box) {
      var fields = Array.from(document.querySelectorAll('input[name="' + CSS.escape(box.dataset.revealWhen) + '"]'));
      var values = box.dataset.revealValue.trim().split(/\s+/);
      var picked = fields.filter(function (input) { return input.checked; }).map(function (input) { return input.value; });
      if (!picked.length) picked = [""];
      box.hidden = !picked.some(function (value) { return values.includes(value); });
      if (box.id) {
        fields.forEach(function (input) { if (values.includes(input.value)) input.setAttribute("aria-controls", box.id); });
      }
      if (!box.hasAttribute("data-reveal-disable")) return;
      box.querySelectorAll(box.hidden ? "input:enabled, select:enabled, textarea:enabled" : "[data-reveal-off]").forEach(function (input) {
        input.disabled = box.hidden;
        input.toggleAttribute("data-reveal-off", box.hidden);
      });
    });
  }
  document.addEventListener("change", function (event) { if (event.target.matches("input")) sync(); });
  rcj.onContent(sync);
})();
