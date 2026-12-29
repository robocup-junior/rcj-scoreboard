// The Ctrl K (⌘K on a Mac) overlay: jump to a page, tournament, match, run, team or person.
// Pages are the links of the sidebar this page shows, so they are exactly what the account may
// open (a page without a sidebar gets the portal's tabs, or the sidebar from the server).
// Recent places, matches, runs, teams and people come from the server (core.web.jump_search),
// which checks each against the caller's permissions.
(function () {
  const dialog = document.getElementById("jump");
  if (!dialog || typeof dialog.showModal !== "function") return;
  const input = document.getElementById("jump-input");
  const list = document.getElementById("jump-list");
  const status = dialog.querySelector("[data-jump-status]");
  const slug = dialog.dataset.slug || "";
  // Without it (a private tournament the account only has records in) there is nothing to search.
  const searchUrl = dialog.dataset.searchUrl || "";

  const platform =
    (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
  const isMac = /mac|iphone|ipad|ipod/i.test(platform);
  for (const hint of document.querySelectorAll("[data-kbar-hint]")) {
    hint.textContent = isMac ? "⌘K" : "Ctrl K"; // not translated
    hint.hidden = false;
  }
  for (const button of document.querySelectorAll("[data-jump-open]")) {
    button.setAttribute("aria-keyshortcuts", isMac ? "Meta+K" : "Control+K"); // not translated
  }

  let opener = null;
  let state = { recent: [], saved: [], tournaments: [] };
  let found = []; // the server's results for `asked`
  let asked = null;
  let failed = ""; // why the search for `asked` did not answer
  let shown = []; // the options of the list, in order
  let active = 0;
  let timer = 0;
  let enter = null; // Enter pressed before the server answered: { q, newTab }

  // ---- pages: what this page's own navigation links ---------------------------------------
  function nameOf(el) {
    if (!el) return "";
    const copy = el.cloneNode(true);
    copy.querySelectorAll(".icon, .count, .side-badge, .dot, .side-grip").forEach((n) => n.remove());
    // A count written into the label, "Drafts (2)", is not part of the page's name.
    return copy.textContent.replace(/\s+/g, " ").trim().replace(/ \(\d+\)$/, "");
  }

  function whereOf(a) {
    const where = [];
    const group = a.closest(".side-group");
    if (group && !a.classList.contains("side-group-link")) where.push(nameOf(group.querySelector(".side-group-link")));
    for (const [body, head] of [[".side-league-body", ".side-league-head a"], [".side-fold-body", ".side-fold-head a"]]) {
      const inside = a.closest(body);
      if (inside) where.push(nameOf(inside.parentElement.querySelector(head)));
    }
    if (!where.length) {
      for (let node = a.closest("[data-nav-node]"); node; node = node.parentElement.closest("[data-nav-node]")) {
        const head = node.querySelector(":scope > .side-section");
        if (head) {
          where.push(nameOf(head));
          break;
        }
      }
    }
    return where.filter(Boolean).join(" › ");
  }

  function sidebar() {
    const own = document.getElementById("app-sidebar");
    if (own) return own;
    if (!state.sidebar) return null;
    return new DOMParser().parseFromString(state.sidebar, "text/html").body;
  }

  function pages() {
    const seen = new Set();
    const out = [];
    function add(item) {
      if (!item.label || seen.has(item.url || item.label)) return;
      seen.add(item.url || item.label);
      out.push(Object.assign({ kind: "page", icon: "›", where: "" }, item));
    }
    const root = sidebar();
    if (root) {
      for (const el of root.querySelectorAll("a[href], form.side-form button.side-item")) {
        const url = el.getAttribute("href");
        // Outside a tournament the tournaments have a group of their own.
        if (!slug && url && /^\/t\/[^/]+\/$/.test(url)) continue;
        const icon = el.querySelector(".icon");
        add({
          label: nameOf(el),
          url: url,
          form: url ? null : el.form || el.closest("form"),
          icon: icon ? icon.textContent.trim() : "›",
          where: el.closest("#nav-pinned") ? gettext("Pinned") : whereOf(el),
        });
      }
    }
    for (const holder of document.querySelectorAll("[data-jump-pages]")) {
      const where = interpolate(gettext("Team portal · %s"), [holder.dataset.jumpPages]);
      for (const a of holder.querySelectorAll("a[href]")) add({ label: nameOf(a), url: a.getAttribute("href"), where: where });
    }
    for (const a of document.querySelectorAll("a[data-jump-page]")) add({ label: a.dataset.jumpPage, url: a.getAttribute("href") });
    for (const item of state.saved || []) add(item);
    return out;
  }

  // ---- matching ---------------------------------------------------------------------------
  const starts = (hay, word) => hay.split(/[^\p{L}\p{N}#]+/u).some((part) => part.startsWith(word));

  // Every word of the query starts a word of the label or of where it sits.
  function score(item, words, q) {
    const label = item.label.toLowerCase();
    const all = label + " " + item.where.toLowerCase();
    if (!words.every((w) => starts(all, w))) return 0;
    if (label.startsWith(q)) return 3;
    return words.every((w) => starts(label, w)) ? 2 : 1;
  }

  function ranked(items, words, q) {
    return items
      .map((item) => ({ item: item, s: score(item, words, q) }))
      .filter((x) => x.s > 0)
      .sort((a, b) => b.s - a.s)
      .map((x) => x.item);
  }

  // [name, items] of each group, in the order shown.
  function groups() {
    const q = input.value.trim().toLowerCase();
    if (!q) {
      // A recent place outside the current tournament names its own.
      const recent = state.recent.map((item) =>
        item.tournament && item.slug !== slug
          ? Object.assign({}, item, { where: item.tournament + " › " + item.where })
          : item
      );
      const first = recent.length ? [gettext("Recent"), recent] : [gettext("Pages"), pages().slice(0, 8)];
      return [first, [gettext("Tournaments"), slug ? [] : state.tournaments || []]];
    }
    const words = q.split(/\s+/);
    const results = asked === q ? found : [];
    const of = (test) => results.filter(test);
    const numbered = (item) => item.kind === "match" || item.kind === "run";
    return [
      [gettext("Exact number or code"), of((item) => item.exact)],
      [gettext("Pages"), ranked(pages(), words, q).slice(0, 8)],
      [gettext("Tournaments"), ranked(slug ? [] : state.tournaments || [], words, q)],
      [gettext("Matches and runs"), of((item) => numbered(item) && !item.exact)],
      [gettext("Teams"), of((item) => item.kind === "team")],
      [gettext("People"), of((item) => item.kind === "person")],
    ];
  }

  // ---- the list ---------------------------------------------------------------------------
  function span(className, text, parent) {
    const el = document.createElement("span");
    el.className = className;
    el.textContent = text;
    parent.append(el);
    return el;
  }

  function option(item, sub) {
    const li = document.createElement("li");
    li.id = "jump-opt-" + shown.length;
    li.className = sub ? "jump-item jump-sub" : "jump-item";
    li.setAttribute("role", "option");
    li.dataset.i = shown.length;
    span("jump-icon", sub ? "↳" : item.icon || "›", li).setAttribute("aria-hidden", "true");
    const text = span("jump-text", "", li);
    span("jump-label", item.label, text);
    if (item.where) span("jump-where", item.where, text);
    for (const line of item.lines || []) span("jump-line", line, text);
    span("jump-enter", "↵", li).setAttribute("aria-hidden", "true");
    shown.push(item);
    return li;
  }

  function highlight() {
    for (const li of list.querySelectorAll(".jump-item")) {
      li.setAttribute("aria-selected", String(Number(li.dataset.i) === active));
    }
    const current = document.getElementById("jump-opt-" + active);
    if (current) {
      input.setAttribute("aria-activedescendant", current.id);
      current.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  // What tells one option from another across a redraw.
  const identity = (item) => [item.url, item.post, item.label, JSON.stringify(item.fields)].join("\n");

  function render() {
    // A choice made with the arrows stays selected when results arrive around it.
    const chosen = active > 0 && shown[active] ? identity(shown[active]) : null;
    shown = [];
    const nodes = [];
    for (const [name, items] of groups()) {
      if (!items.length) continue;
      const head = document.createElement("li");
      head.className = "jump-group";
      head.setAttribute("role", "presentation");
      head.textContent = name;
      nodes.push(head);
      for (const item of items) {
        // A person with nowhere to go (no page the caller opens) is never sent.
        const links = item.links || [];
        const main = item.url || item.post ? item : Object.assign({}, links[0], item, { url: links[0].url });
        nodes.push(option(main, false));
        for (const link of item.url ? links : links.slice(1)) {
          nodes.push(option(Object.assign({ where: "" }, link), true));
        }
      }
    }
    const q = input.value.trim();
    const waiting = q && searchUrl && asked !== q.toLowerCase();
    const failure = failed && asked === q.toLowerCase() ? failed : "";
    if (failure || (!shown.length && q && !waiting)) {
      const empty = document.createElement("li");
      empty.className = "jump-empty";
      empty.setAttribute("role", "presentation");
      empty.textContent = failure || interpolate(gettext("Nothing matches “%s”."), [q]);
      nodes.push(empty);
    }
    list.replaceChildren.apply(list, nodes);
    status.textContent =
      failure || (waiting ? "" : interpolate(ngettext("%s result", "%s results", shown.length), [shown.length]));
    if (chosen) {
      const at = shown.findIndex((item) => identity(item) === chosen);
      if (at >= 0) active = at;
    }
    active = Math.min(active, Math.max(shown.length - 1, 0));
    highlight();
  }

  // ---- the server -------------------------------------------------------------------------
  function loadState() {
    const url = new URL(dialog.dataset.stateUrl, location.href);
    if (slug) url.searchParams.set("t", slug);
    // A page without a sidebar (Home for some accounts) asks the server for it.
    if (!document.getElementById("app-sidebar") && !document.querySelector("[data-jump-pages]")) url.searchParams.set("nav", "1");
    fetch(url, { credentials: "same-origin", headers: { Accept: "application/json", "X-Requested-With": "fetch" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((body) => {
        if (!body) return;
        state = body;
        if (dialog.open) render();
      })
      .catch(() => {}); // the pages of the sidebar still work
  }

  function search() {
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q || !searchUrl) return;
    timer = setTimeout(async () => {
      const reply = await window.rcj.api.post(searchUrl, { q: q }, { key: "jump-search" });
      if (!dialog.open || input.value.trim() !== q) return;
      found = reply.ok ? reply.body.results : [];
      failed = reply.ok ? "" : gettext("The search did not answer. Try again.");
      // Never open something else when the number asked for could not be looked up.
      if (failed) enter = null;
      asked = q.toLowerCase();
      render();
      if (enter && enter.q === q && shown[active]) go(shown[active], enter.newTab);
    }, 150);
  }

  function remember(item) {
    if (item.kind === "person" || !item.url || !item.kind) return;
    fetch(dialog.dataset.stateUrl, {
      method: "POST",
      credentials: "same-origin",
      keepalive: true, // the page is about to change
      headers: { "Content-Type": "application/json", "X-CSRFToken": window.rcj.csrf(), "X-Requested-With": "fetch" },
      body: JSON.stringify({ kind: item.kind, url: item.url, pk: item.pk, label: item.label, where: item.where, icon: item.icon }),
    }).catch(() => {});
  }

  // ---- open, pick, close ------------------------------------------------------------------
  function open(from) {
    // A question of rcj.dialog takes Enter from any field: it is answered first.
    if (window.rcj.dialog.current) return;
    opener = from || document.activeElement;
    input.value = "";
    found = [];
    asked = null;
    failed = "";
    enter = null;
    active = 0;
    dialog.showModal();
    render();
    input.focus();
    loadState();
  }

  function post(item) {
    const form = document.createElement("form");
    form.method = "post";
    form.action = item.post;
    const fields = Object.assign({ csrfmiddlewaretoken: window.rcj.csrf() }, item.fields);
    // A page rendered by a POST may sit on a POST-only address: the desk is the way back then.
    if (dialog.dataset.method === "GET") fields.next = location.pathname + location.search;
    for (const [name, value] of Object.entries(fields)) {
      const field = document.createElement("input");
      field.type = "hidden";
      field.name = name;
      field.value = value;
      form.append(field);
    }
    document.body.append(form);
    form.submit();
  }

  function go(item, newTab) {
    // A person's first link stands for the person, who is not a recent place.
    remember(item);
    dialog.close();
    if (item.post) post(item);
    else if (item.form) item.form.requestSubmit();
    else if (item.row && !newTab && window.rcj.matchPopup) window.rcj.matchPopup(item.row, item.url, item.number, opener);
    else if (newTab) window.open(item.url, "_blank", "noopener");
    else window.location.assign(item.url);
  }

  input.addEventListener("input", () => {
    active = 0;
    enter = null;
    render();
    search();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!shown.length) return;
      active = (active + (event.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length;
      highlight();
    } else if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      const q = input.value.trim();
      const newTab = event.ctrlKey || event.metaKey;
      // An exact number or code goes above the pages: wait for it rather than open a page.
      if (q && searchUrl && asked !== q.toLowerCase()) enter = { q: q, newTab: newTab };
      else if (shown[active]) go(shown[active], newTab);
    }
  });
  // A modal dialog still lets Tab leave for the browser's bar: keep it on the input and Close
  // (the arrows move through the list).
  dialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    event.preventDefault();
    (document.activeElement === input ? dialog.querySelector("[data-jump-close]") : input).focus();
  });
  list.addEventListener("mousemove", (event) => {
    const li = event.target.closest(".jump-item");
    if (li && Number(li.dataset.i) !== active) {
      active = Number(li.dataset.i);
      highlight();
    }
  });
  list.addEventListener("mousedown", (event) => event.preventDefault()); // the input keeps focus
  list.addEventListener("click", (event) => {
    const li = event.target.closest(".jump-item");
    if (li) go(shown[Number(li.dataset.i)], event.ctrlKey || event.metaKey);
  });
  dialog.addEventListener("click", (event) => {
    // A click on the backdrop lands on the dialog itself.
    if (event.target === dialog || event.target.closest("[data-jump-close]")) dialog.close();
  });
  dialog.addEventListener("close", () => {
    clearTimeout(timer);
    enter = null;
    list.replaceChildren(); // no names stay in the page
    if (opener && opener.isConnected) opener.focus();
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-jump-open]");
    if (button) open(button);
  });

  function isTyping(target) {
    if (!target || !target.tagName) return false;
    if (target.isContentEditable) return true;
    if (target.tagName === "INPUT") return !/^(checkbox|radio|button|submit|reset|file|range|color)$/.test(target.type);
    return target.tagName === "TEXTAREA" || target.tagName === "SELECT";
  }

  document.addEventListener("keydown", (event) => {
    if (event.key !== "k" && event.key !== "K") return;
    if (event.altKey || event.shiftKey || event.defaultPrevented) return;
    // Exactly the platform's modifier: Cmd on macOS (Ctrl-K there is a text-editing key).
    if (isMac ? !event.metaKey || event.ctrlKey : !event.ctrlKey || event.metaKey) return;
    if (dialog.open) {
      event.preventDefault();
      dialog.close();
      return;
    }
    // Another field keeps its own Ctrl K (the mail and document editors make a link with it),
    // and another open dialog keeps the keyboard.
    if (isTyping(event.target) || document.querySelector("dialog[open]:modal")) return;
    event.preventDefault();
    open();
  });
})();
