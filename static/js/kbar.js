// The match popup: a results-entry row for one match in the #match-popup dialog, opened by the
// results page's "Enter result for match #" form (data-popup-url) and by the Ctrl K overlay
// (window.rcj.matchPopup). The server renders the row, which is inserted as HTML on purpose
// (same-origin, text/html only, escaped by Django). A 404 shows the miss under the form; any
// other failure falls back to the plain form submit (or the match's edit page), which is also
// what a browser without JS gets.
(function () {
  const dialog = document.getElementById("match-popup");
  const popupBody = document.getElementById("match-popup-body");
  const popupTitle = document.getElementById("match-popup-title");
  if (!dialog || !popupBody || !popupTitle || typeof dialog.showModal !== "function") return;
  let opener = null;

  // The miss note sits just under its form. The form clips its children, so it is a sibling
  // placed by coordinates.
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
    note.textContent = "No match with code \u201c" + code + "\u201d in this tournament.";
    const rect = form.getBoundingClientRect();
    note.style.position = "absolute";
    note.style.top = rect.bottom + window.scrollY + 6 + "px";
    note.style.left = Math.max(8, rect.left + window.scrollX) + "px";
    document.body.appendChild(note);
    misses.set(form, note);
  }

  function openPopup(html, code, focusAfter) {
    const template = document.createElement("template");
    template.innerHTML = html;
    popupBody.replaceChildren(template.content);
    const row = popupBody.querySelector(".mre-row");
    popupTitle.textContent = "Match " + ((row && row.dataset.code) || code);
    opener = focusAfter;
    if (!dialog.open) dialog.showModal();
    // The home score of an enterable row; the heading for a scored or waiting one.
    const home = popupBody.querySelector('input[name="home_goals"]:not(:disabled)');
    (home || popupTitle).focus();
  }

  // The row's HTML, or null when there is no such match.
  function fetchRow(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } }).then(function (res) {
      if (res.status === 404) return null;
      const type = res.headers.get("Content-Type") || "";
      if (!res.ok || type.indexOf("text/html") !== 0) throw new Error("status " + res.status);
      return res.text();
    });
  }

  window.rcj.matchPopup = function (rowUrl, editUrl, number, focusAfter) {
    function full() { window.location.assign(editUrl); }
    fetchRow(rowUrl).then(function (html) {
      if (html === null) full();
      else openPopup(html, number, focusAfter);
    }).catch(full);
  };

  function lookUp(form) {
    const input = form.querySelector('input[name="code"]');
    const code = input.value.trim();
    if (!code) {
      form.submit(); // the server's "Enter a match number." message
      return;
    }
    fetchRow(form.dataset.popupUrl.replace("__CODE__", encodeURIComponent(code)))
      .then(function (html) {
        if (html === null) {
          showMiss(form, code);
          return;
        }
        input.value = "";
        openPopup(html, code, input);
      })
      .catch(function () { form.submit(); });
  }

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
})();
