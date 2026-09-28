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
    toggle.setAttribute("aria-label", open ? "Close navigation menu" : "Open navigation menu");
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
