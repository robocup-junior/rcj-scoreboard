// Top-bar jump box: Ctrl-K (Windows/Linux) or Cmd-K (macOS) focuses the
// match-number input and shows the matching key hint. The browser's own Ctrl-K
// is suppressed, but not while the user is typing in another field. The box is
// a plain GET form: the server opens the match page at its score, or says that
// there is no such match.
(function () {
  const input = document.querySelector("[data-kbar-input]");
  if (!input) return;

  const platform =
    (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
  const isMac = /mac|iphone|ipad|ipod/i.test(platform);

  const hint = document.querySelector("[data-kbar-hint]");
  if (hint) {
    hint.textContent = isMac ? "⌘K" : "Ctrl K";
    hint.hidden = false;
  }
  input.setAttribute("aria-keyshortcuts", isMac ? "Meta+K" : "Control+K");

  function isTyping(target) {
    if (!target || !target.tagName) return false;
    if (target.isContentEditable) return true;
    return ["INPUT", "TEXTAREA", "SELECT"].indexOf(target.tagName) !== -1;
  }

  document.addEventListener("keydown", function (event) {
    if (event.key !== "k" && event.key !== "K") return;
    if (event.altKey || event.shiftKey) return;
    // Exactly the platform's modifier: Cmd on macOS (Ctrl-K there is a text-editing key).
    if (isMac ? !event.metaKey || event.ctrlKey : !event.ctrlKey || event.metaKey) return;
    // Another field keeps its own Ctrl-K; a repeat press in the box re-selects it.
    if (event.target !== input && isTyping(event.target)) return;
    // Narrow screens hide the box with CSS; leave the browser's own Ctrl-K alone then.
    if (input.getClientRects().length === 0) return;
    event.preventDefault();
    input.focus();
    input.select();
  });
})();
