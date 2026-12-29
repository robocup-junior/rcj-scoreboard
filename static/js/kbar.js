// Top-bar jump box: Ctrl-K (Windows/Linux) or Cmd-K (macOS) focuses the
// match-code input and shows the matching key hint. The browser's own Ctrl-K
// is suppressed, but not while the user is typing in another field.
//
// Submitting a jump form that carries data-popup-url (the top-bar box and the
// results page's own field) opens that match in the #match-popup dialog:
// the server renders the results-entry row, which is inserted as HTML on
// purpose (same-origin, text/html only, escaped by Django). A 404 shows the
// miss inline; any other failure falls back to the plain form submit, which
// redirects to the match's edit page, and so does a browser without JS.
(function () {
  const dialog = document.getElementById("match-popup");
  const popupBody = document.getElementById("match-popup-body");
  const popupTitle = document.getElementById("match-popup-title");
  let opener = null;

  // The miss note sits just under its form. The forms clip their children, so it is a
  // sibling placed by coordinates: fixed under the (fixed) top bar, absolute elsewhere.
  const misses = new WeakMap();

  function clearMiss(form) {
    const old = misses.get(form);
    if (old) old.remove();
    misses.delete(form);
  }

  function showMiss(form, code) {
    clearMiss(form);
    const note = document.createElement("div");
    note.className = "jump-miss";
    note.setAttribute("role", "alert");
    const texts = {
      match: gettext("No match with code “%(code)s” in this tournament."),
      run: gettext("No run with code “%(code)s” in this tournament."),
      "match or run": gettext("No match or run with code “%(code)s” in this tournament."), // not translated: the key
    };
    note.textContent = interpolate(texts[form.dataset.jumpTarget || "match"], { code: code }, true);
    const rect = form.getBoundingClientRect();
    const fixed = !!form.closest(".topbar");
    note.style.position = fixed ? "fixed" : "absolute";
    note.style.top = rect.bottom + (fixed ? 0 : window.scrollY) + 6 + "px";
    note.style.left = Math.max(8, rect.left + (fixed ? 0 : window.scrollX)) + "px";
    document.body.appendChild(note);
    misses.set(form, note);
  }

  function openPopup(form, input, html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    popupBody.replaceChildren(template.content);
    const row = popupBody.querySelector(".mre-row");
    popupTitle.textContent = interpolate(
      gettext("Match %(code)s"), { code: (row && row.dataset.code) || input.value.trim() }, true);
    opener = input;
    input.value = "";
    if (!dialog.open) dialog.showModal();
    // The home score of an enterable row; the heading for a scored or waiting one.
    const home = popupBody.querySelector('input[name="home_goals"]:not(:disabled)');
    (home || popupTitle).focus();
  }

  function lookUp(form) {
    const input = form.querySelector('input[name="code"]');
    const code = input.value.trim();
    if (!code) {
      form.submit(); // the server's "Enter a match code." message
      return;
    }
    const url = form.dataset.popupUrl.replace("__CODE__", encodeURIComponent(code));
    fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } })
      .then(function (res) {
        if (res.status === 404) return { miss: true };
        const type = res.headers.get("Content-Type") || "";
        if (res.ok && type.startsWith("application/json")) return res.json();
        if (!res.ok || type.indexOf("text/html") !== 0) throw new Error("status " + res.status);
        return res.text().then(function (html) { return { html: html }; });
      })
      .then(function (result) {
        if (result.run) window.location.assign(result.run);
        else if (result.miss) showMiss(form, code);
        else openPopup(form, input, result.html);
      })
      .catch(function () { form.submit(); });
  }

  if (dialog && popupBody && popupTitle && typeof dialog.showModal === "function") {
    document.addEventListener("submit", function (event) {
      const form = event.target;
      if (!form.matches || !form.matches("form[data-popup-url]")) return;
      event.preventDefault();
      clearMiss(form);
      lookUp(form);
    });
    document.addEventListener("input", function (event) {
      const form = event.target.closest && event.target.closest("form[data-popup-url]");
      if (form) clearMiss(form);
    });
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog || event.target.closest("[data-popup-close]")) dialog.close();
    });
    dialog.addEventListener("close", function () {
      popupBody.replaceChildren();
      if (opener && document.contains(opener)) opener.focus();
      opener = null;
    });
  }

  const input = document.querySelector("[data-kbar-input]");
  if (!input) return;

  const platform =
    (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
  const isMac = /mac|iphone|ipad|ipod/i.test(platform);

  const hint = document.querySelector("[data-kbar-hint]");
  if (hint) {
    hint.textContent = isMac ? "⌘K" : gettext("Ctrl K");
    hint.hidden = false;
  }
  input.setAttribute("aria-keyshortcuts", isMac ? "Meta+K" : "Control+K"); // not translated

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
