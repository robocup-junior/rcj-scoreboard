// Project-wide transient messages: `rcjToast("Saved.", {level: "success"})`.
// Levels match Django's message tags (success, info, warning, error / danger).
// Errors stay until dismissed; everything else fades after a few seconds.
(function () {
  "use strict";

  var DEFAULT_TIMEOUT = 4000;
  var LEVELS = {
    success: "success",
    info: "info",
    warning: "warning",
    error: "danger",
    danger: "danger",
  };

  function container() {
    var node = document.querySelector(".toast-stack");
    if (!node) {
      node = document.createElement("div");
      node.className = "toast-stack";
      node.setAttribute("role", "status");
      node.setAttribute("aria-live", "polite");
      document.body.appendChild(node);
    }
    return node;
  }

  function dismiss(toast) {
    toast.classList.add("toast-leaving");
    // Matches the CSS transition; removing earlier would cut the fade.
    window.setTimeout(function () {
      toast.remove();
    }, 200);
  }

  function toast(message, options) {
    options = options || {};
    var level = LEVELS[options.level] || LEVELS.info;
    var node = document.createElement("div");
    node.className = "toast-item alert alert-" + level;
    node.textContent = message;
    node.addEventListener("click", function () {
      dismiss(node);
    });
    container().appendChild(node);

    var timeout = options.timeout;
    if (timeout === undefined) timeout = level === "danger" ? 0 : DEFAULT_TIMEOUT;
    if (timeout > 0) window.setTimeout(function () { dismiss(node); }, timeout);
    return node;
  }

  window.rcjToast = toast;
})();
