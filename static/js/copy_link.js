// Copy literal text or the current value of a selectable field on the page.
(() => {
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
      showFeedback(button, gettext("Copy unavailable"));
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
      showFeedback(button, gettext("Couldn't copy"));
      return;
    }
    showFeedback(button, gettext("Copied"));
  });
})();
