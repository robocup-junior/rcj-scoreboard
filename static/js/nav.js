// Mobile navigation drawer.
//
// On wide screens the sidebar (templates/_sidebar.html) is a permanent
// rail. Below 760px the theme parks it off-canvas and reveals a hamburger
// (.nav-toggle) in the topbar. This script toggles the .nav-open class on
// the .app shell, which the CSS uses to slide the drawer in and show the
// scrim. It also manages focus, makes the page behind the open drawer
// inert, and closes the drawer on scrim click, Escape, an in-drawer link,
// or when the viewport grows past the mobile breakpoint.
//
// Progressive enhancement: the hamburger stays hidden until this script
// adds `.nav-ready`, so a no-JS page never shows a dead control (matching
// the prior behaviour where the sidebar was simply hidden ≤760px).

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

  // Everything that must go inert while the drawer is open: the main column,
  // the footer, and every topbar control EXCEPT the toggle itself (which
  // stays live as the close control). With only the toggle and the drawer
  // links left focusable, Tab cycles within them — native containment, no
  // manual focus trap needed. The scrim is deliberately excluded so it can
  // still receive the dismiss click.
  const inertTargets = [main, footer].filter(Boolean);
  if (topbar) {
    Array.prototype.forEach.call(topbar.children, function (child) {
      if (child !== toggle) inertTargets.push(child);
    });
  }

  // Reveal the toggle now that the drawer is wired up.
  app.classList.add("nav-ready");

  function setBackgroundInert(on) {
    inertTargets.forEach(function (el) {
      if (on) el.setAttribute("inert", "");
      else el.removeAttribute("inert");
    });
  }

  function setOpen(open) {
    // No-op (and no focus churn) when the state is already what we want, so
    // Escape / resize / scrim handlers are safe to call unconditionally.
    if (open === app.classList.contains("nav-open")) return;
    app.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute(
      "aria-label",
      open ? "Close navigation menu" : "Open navigation menu",
    );
    // Keep focus and the accessibility tree inside the drawer while open;
    // the closed drawer is already removed from both by the theme's
    // `visibility: hidden`.
    setBackgroundInert(open);
    if (open) {
      (sidebar.querySelector("a, button, [tabindex]") || sidebar).focus();
    } else if (mobile.matches) {
      // Only return focus to the toggle when it's the visible control. On a
      // desktop-breakpoint close it's display:none, so leave focus on the
      // now-visible sidebar rail rather than sending it nowhere.
      toggle.focus();
    }
  }

  toggle.addEventListener("click", function () {
    setOpen(!app.classList.contains("nav-open"));
  });

  if (scrim) scrim.addEventListener("click", function () { setOpen(false); });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") setOpen(false);
  });

  // Following a link navigates away (or jumps within the page); either way
  // the drawer should not linger open behind the destination.
  sidebar.addEventListener("click", function (e) {
    if (e.target.closest("a")) setOpen(false);
  });

  // The drawer rules only apply ≤760px, so growing past the breakpoint must
  // not strand an open state (or an inert background) on the desktop layout.
  mobile.addEventListener("change", function (e) {
    if (!e.matches) setOpen(false);
  });
})();
