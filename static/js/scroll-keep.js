// Safety net for server forms not converted to rcj.form yet. Per-path and one arrival only.
(function () {
  "use strict";
  function key(url) { return "rcj-scroll:" + new URL(url || location.href, location.href).pathname; }
  function save(url) { try { sessionStorage.setItem(key(url), JSON.stringify([scrollX, scrollY])); } catch (e) {} }
  window.RCJScrollKeep = { save: save };
  document.addEventListener("submit", function (event) { if (!event.defaultPrevented) save(); });
  window.addEventListener("pageshow", function () {
    try {
      var value = sessionStorage.getItem(key());
      if (!value) return;
      sessionStorage.removeItem(key());
      if (document.querySelector("[data-error-summary]")) return;
      var xy = JSON.parse(value);
      requestAnimationFrame(function () { scrollTo(xy[0], xy[1]); });
    } catch (e) {}
  });
})();
