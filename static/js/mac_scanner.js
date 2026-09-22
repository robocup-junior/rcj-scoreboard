// QR scanner for module MAC inputs: <input data-mac-scan> (fill) and
// <input data-mac-scan-submit> (fill + submit) get a "Scan QR" button that
// opens a camera overlay and decodes with the global jsQR. Needs a secure
// context, getUserMedia and jsQR; otherwise inputs are left untouched.
(function () {
  "use strict";

  var MAC_RE = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/;
  // Only one scanner (one camera stream) is live at a time.
  var activeScanner = null;
  // Decode on a downscaled frame ~10x/s: full-res frames every rAF peg the main thread.
  var MAX_DECODE_EDGE = 640;
  var DECODE_INTERVAL_MS = 100;

  // Mirror of soccer.inspection.normalize_mac; non-MAC payloads fail MAC_RE.
  function normalizeMac(raw) {
    var stripped = raw.trim();
    var candidate = stripped.replace(/[:\-.\s]/g, "");
    if (/^[0-9A-Fa-f]{12}$/.test(candidate)) {
      return candidate.toUpperCase().match(/.{2}/g).join(":");
    }
    return stripped.toUpperCase();
  }

  function supported() {
    return (
      window.isSecureContext &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof window.jsQR === "function"
    );
  }

  function Scanner(input, options) {
    this.input = input;
    this.submitOnFill = !!(options && options.submitOnFill);
    this.stream = null;
    this.raf = null;
    this.overlay = null;
    this.video = null;
    this.closed = false;
    this.onKeydown = null;
    this.lastDecode = 0;
    this.canvas = document.createElement("canvas");
    this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
  }

  Scanner.prototype.open = function () {
    this.buildOverlay();
    var self = this;
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: "environment" } })
      .then(function (stream) {
        // Cancelled while the permission prompt was up: stop the granted stream.
        if (self.closed) {
          stream.getTracks().forEach(function (t) { t.stop(); });
          return;
        }
        self.stream = stream;
        self.video.srcObject = stream;
        var played = self.video.play();
        if (played && typeof played.catch === "function") {
          played.catch(function () {
            self.fail("Camera could not start. Check permissions, or type the MAC.");
          });
        }
        self.raf = requestAnimationFrame(self.tick.bind(self));
      })
      .catch(function () { self.fail("Camera unavailable. Check permissions, or type the MAC."); });
  };

  Scanner.prototype.tick = function () {
    if (this.closed) return;
    var v = this.video;
    var now = window.performance && performance.now ? performance.now() : Date.now();
    if (
      v &&
      v.readyState === v.HAVE_ENOUGH_DATA &&
      (!this.lastDecode || now - this.lastDecode >= DECODE_INTERVAL_MS)
    ) {
      this.lastDecode = now;
      var scale = Math.min(1, MAX_DECODE_EDGE / Math.max(v.videoWidth, v.videoHeight));
      var w = Math.round(v.videoWidth * scale);
      var h = Math.round(v.videoHeight * scale);
      this.canvas.width = w;
      this.canvas.height = h;
      this.ctx.drawImage(v, 0, 0, w, h);
      var img = this.ctx.getImageData(0, 0, w, h);
      // attemptBoth costs nothing on the normal dark-on-light pass and covers a
      // firmware revision flipping the QR polarity.
      var code = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "attemptBoth" });
      if (code) {
        var mac = normalizeMac(code.data);
        if (MAC_RE.test(mac)) {
          this.fill(mac); // fill() closes and cancels the rAF
          return;
        }
      }
    }
    this.raf = requestAnimationFrame(this.tick.bind(this));
  };

  Scanner.prototype.fill = function (mac) {
    this.input.value = mac;
    this.input.dispatchEvent(new Event("input", { bubbles: true }));
    this.close();
    if (this.submitOnFill && this.input.form) {
      if (typeof this.input.form.requestSubmit === "function") this.input.form.requestSubmit();
      else this.input.form.submit();
      return;
    }
    this.input.focus();
  };

  Scanner.prototype.stopCamera = function () {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
    if (this.stream) {
      this.stream.getTracks().forEach(function (t) { t.stop(); });
      this.stream = null;
    }
    if (this.video) this.video.srcObject = null;
  };

  Scanner.prototype.close = function () {
    if (this.closed) return;
    this.closed = true;
    this.stopCamera();
    if (this.onKeydown) {
      document.removeEventListener("keydown", this.onKeydown);
      this.onKeydown = null;
    }
    if (this.overlay && this.overlay.parentNode) this.overlay.parentNode.removeChild(this.overlay);
    this.overlay = null;
    if (activeScanner === this) activeScanner = null;
  };

  // Camera failed after the overlay opened: release it but keep the overlay so
  // the user sees why and can dismiss it.
  Scanner.prototype.fail = function (msg) {
    if (this.closed) return;
    this.stopCamera();
    this.showError(msg);
  };

  Scanner.prototype.showError = function (msg) {
    if (!this.overlay) return;
    var box = this.overlay.querySelector(".mac-scan-body");
    box.innerHTML = "";
    var p = document.createElement("p");
    p.className = "mac-scan-error";
    p.textContent = msg;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "btn btn-outline-secondary";
    close.textContent = "Close";
    close.addEventListener("click", this.close.bind(this));
    box.appendChild(p);
    box.appendChild(close);
  };

  Scanner.prototype.buildOverlay = function () {
    var self = this;
    var overlay = document.createElement("div");
    overlay.className = "mac-scan-overlay";
    var body = document.createElement("div");
    body.className = "mac-scan-body";
    var video = document.createElement("video");
    video.className = "mac-scan-video";
    video.setAttribute("playsinline", "");
    video.muted = true;
    var hint = document.createElement("p");
    hint.className = "mac-scan-hint";
    hint.textContent = "Point the camera at the module's QR code.";
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn btn-outline-secondary";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", this.close.bind(this));

    body.appendChild(video);
    body.appendChild(hint);
    body.appendChild(cancel);
    overlay.appendChild(body);
    overlay.addEventListener("click", function (e) { if (e.target === overlay) self.close(); });

    // Paired with the overlay lifecycle: removed in close() so it never leaks.
    this.onKeydown = function (e) { if (e.key === "Escape") self.close(); };
    document.addEventListener("keydown", this.onKeydown);

    document.body.appendChild(overlay);
    this.overlay = overlay;
    this.video = video;
  };

  function enhance(input, options) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-outline-secondary btn-sm mac-scan-btn";
    btn.textContent = "Scan QR";
    btn.addEventListener("click", function () {
      if (activeScanner) activeScanner.close();
      activeScanner = new Scanner(input, options);
      activeScanner.open();
    });
    input.insertAdjacentElement("afterend", btn);
  }

  function init() {
    if (!supported()) return;
    Array.prototype.forEach.call(document.querySelectorAll("input[data-mac-scan]"), function (input) {
      enhance(input, { submitOnFill: false });
    });
    Array.prototype.forEach.call(document.querySelectorAll("input[data-mac-scan-submit]"), function (input) {
      enhance(input, { submitOnFill: true });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
