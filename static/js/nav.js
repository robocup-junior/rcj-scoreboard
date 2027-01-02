// Mobile navigation drawer: toggles .nav-open on the .app shell (the theme
// slides the sidebar in and shows the scrim), keeps the background inert
// while open, and closes on scrim click, Escape, an in-drawer link or when
// the viewport grows past the mobile breakpoint.
(function () {
  const app = document.querySelector(".app");
  const toggle = document.querySelector(".nav-toggle");
  const sidebar = document.getElementById("app-sidebar");
  if (!app || !toggle || !sidebar) return;

  const scrim = document.querySelector(".nav-scrim");
  const main = document.querySelector(".main");
  const footer = document.querySelector(".site-footer");
  const topbar = toggle.closest(".topbar");
  const mobile = window.matchMedia("(max-width: 760px)");

  // Everything but the toggle (the close control) and the scrim goes inert, so
  // Tab is naturally contained to the drawer without a manual focus trap.
  const inertTargets = [main, footer].filter(Boolean);
  if (topbar) {
    Array.prototype.forEach.call(topbar.children, function (child) {
      if (child !== toggle) inertTargets.push(child);
    });
  }

  // The hamburger stays hidden until this runs, so a no-JS page never shows it.
  app.classList.add("nav-ready");

  function setBackgroundInert(on) {
    inertTargets.forEach(function (el) {
      if (on) el.setAttribute("inert", "");
      else el.removeAttribute("inert");
    });
  }

  function setOpen(open) {
    if (open === app.classList.contains("nav-open")) return;
    app.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute("aria-label", open ? gettext("Close navigation menu") : gettext("Open navigation menu"));
    setBackgroundInert(open);
    if (open) {
      (sidebar.querySelector("a, button, [tabindex]") || sidebar).focus();
    } else if (mobile.matches) {
      // On a desktop-breakpoint close the toggle is display:none; leave focus alone.
      toggle.focus();
    }
  }

  toggle.addEventListener("click", function () { setOpen(!app.classList.contains("nav-open")); });
  if (scrim) scrim.addEventListener("click", function () { setOpen(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") setOpen(false); });
  sidebar.addEventListener("click", function (e) { if (e.target.closest("a")) setOpen(false); });
  mobile.addEventListener("change", function (e) { if (!e.matches) setOpen(false); });
})();

// Sidebar folds (templates/_sidebar.html): each toggle folds the node it
// controls. The choice is remembered per browser; the branch holding the current
// page (data-nav-current) always starts open, as the server rendered it, and is
// remembered open too, so leaving the page never folds a branch on its own.
(function () {
  const sidebar = document.getElementById("app-sidebar");
  if (!sidebar) return;
  const PREFIX = "rcj.nav.";

  function remembered(node) {
    return window.rcj.local.get(PREFIX + node);
  }
  function remember(node, open) {
    window.rcj.local.set(PREFIX + node, open ? "1" : "0");
  }
  function setOpen(toggle, open) {
    const body = document.getElementById(toggle.getAttribute("aria-controls"));
    if (!body) return;
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    body.hidden = !open;
  }

  function wire(toggle) {
    const node = toggle.closest("[data-nav-node]");
    if (!node) return;
    const saved = remembered(node.dataset.navNode);
    // Open every section around the active link, including nested groups.
    if (node.hasAttribute("data-nav-current") || node.querySelector(".active")) {
      remember(node.dataset.navNode, true);
    } else if (saved !== null) {
      setOpen(toggle, saved === "1");
    }
    toggle.addEventListener("click", function () {
      const open = toggle.getAttribute("aria-expanded") !== "true";
      setOpen(toggle, open);
      remember(node.dataset.navNode, open);
    });
  }
  sidebar.querySelectorAll(".side-toggle").forEach(wire);

  // A form saved in place (rcj.form) swaps its own block only. A league whose stages that save
  // made, renamed or removed is drawn again from the answer, open or folded as it was.
  function stages(league) {
    return Array.prototype.map.call(league.querySelectorAll("a[data-pin-key]"), function (link) {
      return link.dataset.pinKey + " " + link.getAttribute("href") + " " + link.textContent;
    }).join("\n");
  }
  document.addEventListener("rcj:form-saved", function (e) {
    sidebar.querySelectorAll(".side-league").forEach(function (old) {
      const answer = e.detail.page.querySelector(
        '#app-sidebar .side-league[data-nav-node="' + old.dataset.navNode + '"]'
      );
      if (!answer || stages(answer) === stages(old)) return;
      const league = document.importNode(answer, true);
      const was = old.querySelector(".side-toggle");
      old.replaceWith(league);
      const toggle = league.querySelector(".side-toggle");
      if (toggle) {
        wire(toggle);
        if (was) setOpen(toggle, was.getAttribute("aria-expanded") === "true");
      }
      document.dispatchEvent(new CustomEvent("nav:redrawn", { detail: { root: league } }));
    });
  });
})();

// Switching the language reloads the page (templates/_language_menu.html), so
// ask first when something was entered, or when the server sent a form back with its problems.
(function () {
  let entered = Boolean(document.querySelector("[data-error-summary]"));
  function note(e) {
    const form = e.target.closest("form");
    if (form && form.method === "post") entered = true;
  }
  document.addEventListener("input", note);
  document.addEventListener("change", note);
  document.addEventListener("picklist:change", note); // Clear changes the ticks without a "change"
  // The ranked picker's buttons fill its fields without an event.
  document.addEventListener("click", function (e) { if (e.target.closest(".ranker-item button")) note(e); });
  document.addEventListener("submit", function (e) {
    if (!e.target.matches("[data-language-form]")) return;
    // A filter changes the address without a new page: come back to what is shown now.
    e.target.elements.next.value = location.pathname + location.search;
    if (!entered) return;
    if (!window.confirm(gettext("Switch the language? What you entered on this page and did not save is lost."))) {
      e.preventDefault();
    }
  });
})();
