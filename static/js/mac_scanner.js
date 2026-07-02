// Progressive-enhancement QR scanner for module MAC inputs (issue #67).
// Targets <input data-mac-scan>: injects a "Scan QR" button that opens a
// camera overlay, decodes a QR via the global jsQR, and fills the input
// with the normalized MAC. Requires a secure context + getUserMedia + the
// global jsQR (static/js/jsqr.min.js, loaded before this file). With any of
// those missing, inputs are untouched and manual typing still works.
(function () {
  "use strict";

  var MAC_RE = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/;

  // At most one scanner (and therefore one camera stream) is ever live;
  // opening a new one closes the previous, so repeated clicks cannot leak
  // overlapping overlays/streams.
  var activeScanner = null;

  // The <video> preview renders independently; these only bound the decode
  // work. Phones expose 1080p/4K rear cameras, and running jsQR on a full
  // ~2MP frame every animation frame pegs the main thread and makes the
  // overlay janky. Downscale the decode frame and decode ~10×/s instead —
  // plenty to catch a held-up QR, with the preview staying smooth.
  var MAX_DECODE_EDGE = 640;
  var DECODE_INTERVAL_MS = 100;

  // Mirror of soccer.inspection.normalize_mac: strip :/-/./whitespace; if
  // the remainder is exactly 12 hex digits, uppercase and re-colon it.
  // Anything else is upper-cased and will fail MAC_RE (so it is ignored).
  function normalizeMac(raw) {
    var stripped = raw.trim();
    var candidate = stripped.replace(/[:\-.\s]/g, "");
    if (/^[0-9A-Fa-f]{12}$/.test(candidate)) {
      candidate = candidate.toUpperCase();
      return candidate.match(/.{2}/g).join(":");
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
        // The user may have cancelled (or another scanner opened) while the
        // permission prompt was up: never attach a stream to a dead scanner,
        // and stop the one we were just granted so the camera light goes off.
        if (self.closed) {
          stream.getTracks().forEach(function (t) {
            t.stop();
          });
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
      .catch(function () {
        self.fail("Camera unavailable. Check permissions, or type the MAC.");
      });
  };

  Scanner.prototype.tick = function () {
    if (this.closed) return;
    var v = this.video;
    var now =
      window.performance && performance.now ? performance.now() : Date.now();
    if (
      v &&
      v.readyState === v.HAVE_ENOUGH_DATA &&
      (!this.lastDecode || now - this.lastDecode >= DECODE_INTERVAL_MS)
    ) {
      this.lastDecode = now;
      // Downscale the camera frame so jsQR stays cheap on high-res cameras.
      var scale = Math.min(1, MAX_DECODE_EDGE / Math.max(v.videoWidth, v.videoHeight));
      var w = Math.round(v.videoWidth * scale);
      var h = Math.round(v.videoHeight * scale);
      this.canvas.width = w;
      this.canvas.height = h;
      this.ctx.drawImage(v, 0, 0, w, h);
      var img = this.ctx.getImageData(0, 0, w, h);
      // The module firmware renders the QR dark-on-light (it fills the OLED
      // lit/white then draws the modules dark), so the normal polarity decodes
      // on the first pass. "attemptBoth" (jsQR's default) costs nothing extra
      // on that success and only tries the inverted pass as a fallback, which
      // future-proofs against a hardware/firmware revision flipping polarity.
      var code = window.jsQR(img.data, img.width, img.height, {
        inversionAttempts: "attemptBoth",
      });
      if (code) {
        var mac = normalizeMac(code.data);
        if (MAC_RE.test(mac)) {
          this.fill(mac);
          return; // fill() -> close() cancels the rAF; do not reschedule.
        }
        // Non-MAC QR code: ignore and keep scanning.
      }
    }
    this.raf = requestAnimationFrame(this.tick.bind(this));
  };

  Scanner.prototype.fill = function (mac) {
    this.input.value = mac;
    this.input.dispatchEvent(new Event("input", { bubbles: true }));
    this.close();
    if (this.submitOnFill && this.input.form) {
      if (typeof this.input.form.requestSubmit === "function") {
        this.input.form.requestSubmit();
      } else {
        this.input.form.submit();
      }
      return;
    }
    this.input.focus();
  };

  Scanner.prototype.stopCamera = function () {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
    if (this.stream) {
      this.stream.getTracks().forEach(function (t) {
        t.stop();
      });
      this.stream = null;
    }
    if (this.video) this.video.srcObject = null;
  };

  Scanner.prototype.close = function () {
    if (this.closed) return; // idempotent: double Cancel / fill-then-close
    this.closed = true;
    this.stopCamera();
    if (this.onKeydown) {
      document.removeEventListener("keydown", this.onKeydown);
      this.onKeydown = null;
    }
    if (this.overlay && this.overlay.parentNode) {
      this.overlay.parentNode.removeChild(this.overlay);
    }
    this.overlay = null;
    if (activeScanner === this) activeScanner = null;
  };

  // Camera failed after the overlay opened: release the camera but keep the
  // overlay so the user sees why and can dismiss it. Manual entry is intact.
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
    overlay.addEventListener("click", function (e) {
      if (e.target === overlay) self.close();
    });

    // Escape closes the modal, matching the keyboard convention used
    // elsewhere (match_results_entry.js). Removed in close() so the handler
    // is paired with the overlay lifecycle and never leaks across scanners.
    this.onKeydown = function (e) {
      if (e.key === "Escape") self.close();
    };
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
    var fillOnlyInputs = document.querySelectorAll("input[data-mac-scan]");
    Array.prototype.forEach.call(fillOnlyInputs, function (input) {
      enhance(input, { submitOnFill: false });
    });
    var submitInputs = document.querySelectorAll("input[data-mac-scan-submit]");
    Array.prototype.forEach.call(submitInputs, function (input) {
      enhance(input, { submitOnFill: true });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
