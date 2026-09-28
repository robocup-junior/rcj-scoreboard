// QR scanner for module MAC inputs: <input data-mac-scan> (fill) and
// <input data-mac-scan-submit> (fill + submit) get a "Scan QR" button that
// opens a camera overlay and decodes with the global jsQR. Needs a secure
// context, getUserMedia and jsQR; otherwise inputs are left untouched.
(function () {
  "use strict";

  var MAC_RE = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/;
  // Decode on a downscaled frame ~10x/s: full-res frames every rAF peg the main thread.
  var MAX_DECODE_EDGE = 640;
  var DECODE_INTERVAL_MS = 100;
  // Only one scanner (one camera stream) is live at a time.
  var activeScanner = null;

  // Mirror of soccer.inspection.normalize_mac; non-MAC payloads fail MAC_RE.
  function normalizeMac(raw) {
    var stripped = raw.trim().toUpperCase();
    var candidate = stripped.replace(/[:\-.\s]/g, "");
    return /^[0-9A-F]{12}$/.test(candidate) ? candidate.match(/.{2}/g).join(":") : stripped;
  }

  function supported() {
    return (
      window.isSecureContext &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof window.jsQR === "function"
    );
  }

  function makeElement(tag, className, text) {
    var el = document.createElement(tag);
    el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  function makeButton(label, onClick) {
    var btn = makeElement("button", "btn btn-outline-secondary", label);
    btn.type = "button";
    btn.addEventListener("click", onClick);
    return btn;
  }

  function stopTracks(stream) {
    stream.getTracks().forEach(function (t) { t.stop(); });
  }

  function Scanner(input, submitOnFill) {
    this.input = input;
    this.submitOnFill = submitOnFill;
    this.stream = null;
    this.raf = null;
    this.overlay = null;
    this.video = null;
    this.closed = false;
    this.lastDecode = -Infinity;
    this.canvas = document.createElement("canvas");
    this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
    this.onKeydown = this.handleKeydown.bind(this);
  }

  Scanner.prototype.open = function () {
    this.buildOverlay();
    var self = this;
    var cameraFailed = function () {
      self.fail("Camera could not start. Check permissions, or type the MAC.");
    };
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: "environment" } })
      .then(function (stream) {
        // Cancelled while the permission prompt was up: stop the granted stream.
        if (self.closed) return stopTracks(stream);
        self.stream = stream;
        self.video.srcObject = stream;
        var played = self.video.play();
        if (played && typeof played.catch === "function") played.catch(cameraFailed);
        self.raf = requestAnimationFrame(self.tick.bind(self));
      })
      .catch(function () { self.fail("Camera unavailable. Check permissions, or type the MAC."); });
  };

  Scanner.prototype.tick = function () {
    if (this.closed) return;
    var v = this.video;
    var now = performance.now();
    if (v.readyState === v.HAVE_ENOUGH_DATA && now - this.lastDecode >= DECODE_INTERVAL_MS) {
      this.lastDecode = now;
      var scale = Math.min(1, MAX_DECODE_EDGE / Math.max(v.videoWidth, v.videoHeight));
      var w = Math.round(v.videoWidth * scale);
      var h = Math.round(v.videoHeight * scale);
      this.canvas.width = w;
      this.canvas.height = h;
      this.ctx.drawImage(v, 0, 0, w, h);
      var img = this.ctx.getImageData(0, 0, w, h);
      // attemptBoth also covers a firmware revision flipping the QR polarity.
      var code = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "attemptBoth" });
      var mac = code ? normalizeMac(code.data) : "";
      if (MAC_RE.test(mac)) return this.fill(mac);
    }
    this.raf = requestAnimationFrame(this.tick.bind(this));
  };

  Scanner.prototype.fill = function (mac) {
    this.input.value = mac;
    this.input.dispatchEvent(new Event("input", { bubbles: true }));
    this.close();
    var form = this.input.form;
    if (!this.submitOnFill || !form) return this.input.focus();
    if (typeof form.requestSubmit === "function") form.requestSubmit();
    else form.submit();
  };

  Scanner.prototype.stopCamera = function () {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
    if (this.stream) stopTracks(this.stream);
    this.stream = null;
    if (this.video) this.video.srcObject = null;
  };

  Scanner.prototype.handleKeydown = function (e) {
    if (e.key === "Escape") this.close();
  };

  Scanner.prototype.close = function () {
    if (this.closed) return;
    this.closed = true;
    this.stopCamera();
    document.removeEventListener("keydown", this.onKeydown);
    if (this.overlay) this.overlay.remove();
    this.overlay = null;
    if (activeScanner === this) activeScanner = null;
  };

  // Camera failed after the overlay opened: release it but keep the overlay so
  // the user sees why and can dismiss it.
  Scanner.prototype.fail = function (msg) {
    if (this.closed) return;
    this.stopCamera();
    var body = this.overlay.querySelector(".mac-scan-body");
    body.replaceChildren(
      makeElement("p", "mac-scan-error", msg),
      makeButton("Close", this.close.bind(this))
    );
  };

  Scanner.prototype.buildOverlay = function () {
    var self = this;
    var overlay = makeElement("div", "mac-scan-overlay");
    var body = makeElement("div", "mac-scan-body");
    var video = makeElement("video", "mac-scan-video");
    video.setAttribute("playsinline", "");
    video.muted = true;
    body.append(
      video,
      makeElement("p", "mac-scan-hint", "Point the camera at the module's QR code."),
      makeButton("Cancel", this.close.bind(this))
    );
    overlay.appendChild(body);
    overlay.addEventListener("click", function (e) { if (e.target === overlay) self.close(); });
    // Removed again in close() so the listener never outlives the overlay.
    document.addEventListener("keydown", this.onKeydown);
    document.body.appendChild(overlay);
    this.overlay = overlay;
    this.video = video;
  };

  function enhance(input, submitOnFill) {
    var btn = makeElement("button", "btn btn-outline-secondary btn-sm mac-scan-btn", "Scan QR");
    btn.type = "button";
    btn.addEventListener("click", function () {
      if (activeScanner) activeScanner.close();
      activeScanner = new Scanner(input, submitOnFill);
      activeScanner.open();
    });
    input.insertAdjacentElement("afterend", btn);
  }

  function init() {
    if (!supported()) return;
    document.querySelectorAll("input[data-mac-scan]").forEach(function (input) {
      enhance(input, false);
    });
    document.querySelectorAll("input[data-mac-scan-submit]").forEach(function (input) {
      enhance(input, true);
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
