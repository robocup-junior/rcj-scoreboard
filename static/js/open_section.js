// Opens the folded card a link leads to (the volunteer page's sections, people/volunteer_form.html):
// on load for the address's #section, and on every link inside the page, also the links of an error
// summary to a field in a folded card.
(function () {
  "use strict";

  function open(hash, scroll) {
    var target = hash.length > 1 && document.getElementById(decodeURIComponent(hash.slice(1)));
    var card = target && target.closest("details");
    if (!card) return;
    card.open = true;
    if (scroll) target.scrollIntoView();
  }

  // In the capture phase: before error_summary's own scroll and before the browser follows it.
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest('a[href^="#"]');
    if (link) open(link.getAttribute("href"), false);
  }, true);
  window.addEventListener("hashchange", function () { open(location.hash, true); });
  open(location.hash, true);
})();
