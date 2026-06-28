// Mobile navigation drawer.
//
// On wide screens the sidebar (templates/_sidebar.html) is a permanent
// rail. Below 760px the theme parks it off-canvas and reveals a hamburger
// (.nav-toggle) in the topbar. This script toggles the .nav-open class on
// the .app shell, which the CSS uses to slide the drawer in and show the
// scrim. It also closes the drawer on scrim click, Escape, and after a
// nav link is followed.
//
// Progressive enhancement: with JS disabled the toggle is inert and the
// drawer stays parked, matching the prior behaviour where the sidebar was
// simply hidden on small screens.

(function () {
  const app = document.querySelector(".app");
  const toggle = document.querySelector(".nav-toggle");
  if (!app || !toggle) return;

  const sidebar = document.getElementById("app-sidebar");
  const scrim = document.querySelector(".nav-scrim");

  function setOpen(open) {
    app.classList.toggle("nav-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  }

  toggle.addEventListener("click", function () {
    setOpen(!app.classList.contains("nav-open"));
  });

  if (scrim) {
    scrim.addEventListener("click", function () {
      setOpen(false);
    });
  }

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") setOpen(false);
  });

  // Following a link navigates away (or jumps within the page); either way
  // the drawer should not linger open behind the destination.
  if (sidebar) {
    sidebar.addEventListener("click", function (e) {
      if (e.target.closest("a")) setOpen(false);
    });
  }
})();
