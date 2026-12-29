// The one camera component (IN-11): a live view in an overlay on any device whose browser offers
// HTML5 camera access (navigator.mediaDevices.getUserMedia), over HTTPS.
//   RCJCamera.supported()      -> true when a camera can be opened here
//   RCJCamera.reason()         -> why not (one line), "" when supported
//   RCJCamera.photo({onPhoto(file), onFail()})       still capture; onFail when no camera opens
//   RCJCamera.scan({accept(text)->value|"", onCode(value), hint})  QR scan (needs window.jsQR)
// facingMode is a preference ({ideal: "environment"}), never a requirement, so a laptop's
// front camera works. With several cameras there is a camera switch.
(function () {
  "use strict";

  var MAX_DECODE_EDGE = 640;
  var DECODE_INTERVAL_MS = 100;
  var active = null;

  function hasApi() {
    return Boolean(navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function");
  }

  function reason() {
    if (!window.isSecureContext) return gettext("The camera needs a secure (HTTPS) page.");
    if (!hasApi()) return gettext("This browser cannot open the camera.");
    return "";
  }

  function supported() {
    return reason() === "";
  }

  var el = window.rcj.el;

  function button(label, onClick, className) {
    var b = el("button", className || "btn btn-outline-secondary", label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function stopTracks(stream) {
    stream.getTracks().forEach(function (t) { t.stop(); });
  }

  function Session(opts) {
    this.opts = opts;
    this.stream = null;
    this.raf = null;
    this.closed = false;
    this.deviceIds = [];
    this.deviceIndex = -1;
    this.lastDecode = -Infinity;
    this.canvas = document.createElement("canvas");
    this.onKeydown = this.keydown.bind(this);
  }

  Session.prototype.open = function () {
    var self = this;
    var overlay = el("div", "mac-scan-overlay camera-overlay");
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-label", this.opts.mode === "scan" ? gettext("Scan a QR code") : gettext("Take a photo"));
    var body = el("div", "mac-scan-body");
    this.video = el("video", "mac-scan-video");
    this.video.setAttribute("playsinline", "");
    this.video.muted = true;
    this.hint = el("p", "mac-scan-hint", this.opts.hint || (this.opts.mode === "scan"
      ? gettext("Point the camera at the QR code.") : gettext("Frame the robot, then press Take photo.")));
    this.actions = el("div", "d-flex gap-2 justify-content-center flex-wrap");
    if (this.opts.mode === "photo") {
      this.actions.append(button(gettext("Take photo"), this.capture.bind(this), "btn btn-primary"));
    }
    this.switchBtn = button(gettext("Switch camera"), this.switchCamera.bind(this));
    this.switchBtn.hidden = true;
    this.actions.append(this.switchBtn, button(pgettext("button", "Cancel"), this.close.bind(this)));
    body.append(this.video, this.hint, this.actions);
    overlay.appendChild(body);
    overlay.addEventListener("click", function (e) { if (e.target === overlay) self.close(); });
    document.addEventListener("keydown", this.onKeydown);
    document.body.appendChild(overlay);
    this.overlay = overlay;
    this.body = body;
    this.start(null);
  };

  Session.prototype.start = function (deviceId) {
    var self = this;
    if (this.stream) { stopTracks(this.stream); this.stream = null; }
    var video = deviceId ? { deviceId: { exact: deviceId } } : { facingMode: { ideal: "environment" } };
    if (this.opts.mode === "photo") {
      // A browser opens a camera at 640x480 unless asked for more: a photo asks for the most.
      video.width = { ideal: 4096 };
      video.height = { ideal: 3072 };
    }
    navigator.mediaDevices.getUserMedia({ video: video, audio: false }).then(function (stream) {
      if (self.closed) return stopTracks(stream);
      self.stream = stream;
      self.video.srcObject = stream;
      var played = self.video.play();
      if (played && typeof played.catch === "function") played.catch(function () { self.fail(); });
      self.listCameras(stream);
      if (self.opts.mode === "scan" && !self.raf) self.raf = requestAnimationFrame(self.tick.bind(self));
    }).catch(function () { self.fail(); });
  };

  Session.prototype.listCameras = function (stream) {
    var self = this;
    if (!navigator.mediaDevices.enumerateDevices) return;
    navigator.mediaDevices.enumerateDevices().then(function (devices) {
      self.deviceIds = devices.filter(function (d) { return d.kind === "videoinput" && d.deviceId; })
        .map(function (d) { return d.deviceId; });
      var current = stream.getVideoTracks()[0];
      var id = current && current.getSettings && current.getSettings().deviceId;
      self.deviceIndex = Math.max(0, self.deviceIds.indexOf(id));
      self.switchBtn.hidden = self.deviceIds.length < 2;
    }).catch(function () {});
  };

  Session.prototype.switchCamera = function () {
    if (this.deviceIds.length < 2) return;
    this.deviceIndex = (this.deviceIndex + 1) % this.deviceIds.length;
    this.start(this.deviceIds[this.deviceIndex]);
  };

  Session.prototype.capture = function () {
    var v = this.video;
    if (!v.videoWidth) return;
    var self = this;
    this.canvas.width = v.videoWidth;
    this.canvas.height = v.videoHeight;
    this.canvas.getContext("2d").drawImage(v, 0, 0);
    this.canvas.toBlob(function (blob) {
      if (!blob) return self.fail();
      var file = new File([blob], "robot-photo.jpg", { type: "image/jpeg", lastModified: Date.now() });
      self.close();
      self.opts.onPhoto(file);
    }, "image/jpeg", 0.92);
  };

  Session.prototype.tick = function () {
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
      var ctx = this.canvas.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(v, 0, 0, w, h);
      var img = ctx.getImageData(0, 0, w, h);
      var code = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "attemptBoth" });
      var value = code ? this.opts.accept(code.data) : "";
      if (value) {
        this.close();
        return this.opts.onCode(value);
      }
    }
    this.raf = requestAnimationFrame(this.tick.bind(this));
  };

  Session.prototype.fail = function () {
    if (this.closed) return;
    if (this.stream) { stopTracks(this.stream); this.stream = null; }
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
    var msg = el("p", "mac-scan-error", this.opts.fallback
      ? interpolate(gettext("Camera unavailable. Check the permission for this page, or %(fallback)s."),
        { fallback: this.opts.fallback }, true)
      : gettext("Camera unavailable. Check the permission for this page."));
    this.body.replaceChildren(msg, button(gettext("Close"), this.close.bind(this)));
    if (this.opts.onFail) this.opts.onFail();
  };

  Session.prototype.keydown = function (e) { if (e.key === "Escape") this.close(); };

  Session.prototype.close = function () {
    if (this.closed) return;
    this.closed = true;
    if (this.raf) cancelAnimationFrame(this.raf);
    if (this.stream) stopTracks(this.stream);
    if (this.video) this.video.srcObject = null;
    document.removeEventListener("keydown", this.onKeydown);
    if (this.overlay) this.overlay.remove();
    if (active === this) active = null;
  };

  function start(opts) {
    if (!supported()) return false;
    if (active) active.close();
    active = new Session(opts);
    active.open();
    return true;
  }

  window.RCJCamera = {
    supported: supported,
    reason: reason,
    photo: function (opts) {
      return start({ mode: "photo", onPhoto: opts.onPhoto, onFail: opts.onFail, hint: opts.hint, fallback: opts.fallback });
    },
    scan: function (opts) {
      if (typeof window.jsQR !== "function") return false;
      return start({ mode: "scan", accept: opts.accept, onCode: opts.onCode, hint: opts.hint, fallback: opts.fallback });
    },
  };
})();
