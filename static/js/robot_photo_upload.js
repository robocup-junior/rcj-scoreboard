// Robot photo upload: downscale/re-encode the chosen image in the browser
// (max 1920px edge, JPEG 0.8) before POSTing, falling back to the original
// file whenever that fails or does not shrink it.
(() => {
  "use strict";

  const MAX_EDGE = 1920;
  const JPEG_QUALITY = 0.8;

  function hasSupport() {
    const canvas = document.createElement("canvas");
    return Boolean(window.FormData && window.URL && canvas.getContext && canvas.toBlob);
  }

  function jpgName(file) {
    const base = (file.name || "robot-photo").replace(/\.[^.]*$/, "") || "robot-photo";
    return `${base}.jpg`;
  }

  function loadImageFromFile(file) {
    if (window.createImageBitmap) {
      return window.createImageBitmap(file, { imageOrientation: "from-image" });
    }
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const image = new Image();
      image.onload = () => {
        URL.revokeObjectURL(url);
        resolve(image);
      };
      image.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error("Could not decode image"));
      };
      image.src = url;
    });
  }

  function dimensionsFor(width, height) {
    const longest = Math.max(width, height);
    if (longest <= MAX_EDGE) return { width, height };
    const scale = MAX_EDGE / longest;
    return {
      width: Math.max(1, Math.round(width * scale)),
      height: Math.max(1, Math.round(height * scale)),
    };
  }

  function canvasToBlob(canvas) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(
        (blob) => (blob ? resolve(blob) : reject(new Error("Could not encode image"))),
        "image/jpeg",
        JPEG_QUALITY
      );
    });
  }

  async function optimizeFile(file) {
    if (!file || !file.type || !file.type.startsWith("image/")) return file;
    const decoded = await loadImageFromFile(file);
    const sourceWidth = decoded.width || decoded.naturalWidth;
    const sourceHeight = decoded.height || decoded.naturalHeight;
    if (!sourceWidth || !sourceHeight) return file;

    const target = dimensionsFor(sourceWidth, sourceHeight);
    const canvas = document.createElement("canvas");
    canvas.width = target.width;
    canvas.height = target.height;
    const context = canvas.getContext("2d", { alpha: false });
    context.fillStyle = "#fff";
    context.fillRect(0, 0, target.width, target.height);
    context.drawImage(decoded, 0, 0, target.width, target.height);
    if (decoded.close) decoded.close();

    const blob = await canvasToBlob(canvas);
    if (blob.size >= file.size) return file;
    return new File([blob], jpgName(file), { type: "image/jpeg", lastModified: Date.now() });
  }

  async function submitEnhanced(form, file) {
    const formData = new FormData(form);
    formData.set("image", file, file.name);
    // redirect: "manual" keeps fetch from following the view's 302, which would
    // drain the queued flash messages before the reload below renders them.
    const response = await fetch(form.action, {
      method: "POST",
      body: formData,
      credentials: "same-origin",
      redirect: "manual",
    });
    // An archived tournament answers 423 without a flash message, so say it here.
    if (response.status === 423) return false;
    window.location.reload();
    return true;
  }

  function enhanceForm(form) {
    const input = form.querySelector("[data-robot-photo-input]");
    if (!input || !hasSupport()) return;
    const status = form.querySelector("[data-robot-photo-status]");
    const button = form.querySelector('button[type="submit"]');
    const setStatus = (message) => {
      if (status) status.textContent = message;
    };
    const setBusy = (busy) => {
      if (button) button.disabled = busy;
    };

    form.addEventListener("submit", async (event) => {
      const file = input.files && input.files[0];
      if (!file) return;

      event.preventDefault();
      setBusy(true);
      setStatus("Preparing photo…");
      const uploadFile = await optimizeFile(file).catch(() => file);
      setStatus(uploadFile === file ? "Uploading original photo…" : "Uploading optimized photo…");
      try {
        if (!(await submitEnhanced(form, uploadFile))) {
          setBusy(false);
          setStatus("Tournament is archived; photos are locked.");
        }
      } catch (_error) {
        setBusy(false);
        setStatus("Upload failed. Please try again.");
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach(enhanceForm);
  });
})();
