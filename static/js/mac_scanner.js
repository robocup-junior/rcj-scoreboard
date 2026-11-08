// QR scanner for module MAC inputs: <input data-mac-scan> (fill) and <input data-mac-scan-submit>
// (fill + submit) get a "Scan QR" button that opens the shared camera component (camera.js).
// Without camera access the input stays as it is and one line says why.
(function () {
  "use strict";

  var MAC_RE = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/;

  // Mirror of soccer.inspection.normalize_mac; non-MAC payloads fail MAC_RE.
  function normalizeMac(raw) {
    var stripped = raw.trim().toUpperCase();
    var candidate = stripped.replace(/[:\-.\s]/g, "");
    return /^[0-9A-F]{12}$/.test(candidate) ? candidate.match(/.{2}/g).join(":") : stripped;
  }

  function accept(text) {
    var mac = normalizeMac(text);
    return MAC_RE.test(mac) ? mac : "";
  }

  function enhance(input, submitOnFill) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-outline-secondary btn-sm mac-scan-btn";
    btn.textContent = "Scan QR";
    btn.addEventListener("click", function () {
      RCJCamera.scan({
        accept: accept,
        hint: "Point the camera at the module's QR code.",
        fallback: "type the MAC",
        onCode: function (mac) {
          input.value = mac;
          input.dispatchEvent(new Event("input", { bubbles: true }));
          var form = input.form;
          if (!submitOnFill || !form) return input.focus();
          if (typeof form.requestSubmit === "function") form.requestSubmit();
          else form.submit();
        },
      });
    });
    input.insertAdjacentElement("afterend", btn);
  }

  function init() {
    var inputs = document.querySelectorAll("input[data-mac-scan], input[data-mac-scan-submit]");
    if (!inputs.length) return;
    if (!window.RCJCamera || !RCJCamera.supported() || typeof window.jsQR !== "function") {
      var why = window.RCJCamera ? RCJCamera.reason() : "";
      inputs.forEach(function (input) {
        var note = document.createElement("span");
        note.className = "muted small mac-scan-reason";
        note.textContent = "Scanning is not available: " + (why || "this browser cannot open the camera") + " Type the MAC.";
        input.insertAdjacentElement("afterend", note);
      });
      return;
    }
    document.querySelectorAll("input[data-mac-scan]").forEach(function (i) { enhance(i, false); });
    document.querySelectorAll("input[data-mac-scan-submit]").forEach(function (i) { enhance(i, true); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
