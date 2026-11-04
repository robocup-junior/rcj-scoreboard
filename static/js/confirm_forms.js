// Asks before a form marked data-confirm is submitted (rotating or turning off a join link
// breaks printed QR codes; declining a request mails the person). Loaded on every page by
// base.html, so no page can ship such a form unguarded. Without JS the form submits directly.
(function () {
  "use strict";
  document.addEventListener("submit", function (e) {
    var form = e.target.closest && e.target.closest("form[data-confirm]");
    if (form && !window.confirm(form.getAttribute("data-confirm"))) e.preventDefault();
  });
})();
