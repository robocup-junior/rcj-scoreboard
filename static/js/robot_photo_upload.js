(() => {
  "use strict";

  const MAX_EDGE = 1920;
  const JPEG_QUALITY = 0.8;

  function hasSupport() {
    const canvas = document.createElement("canvas");
    return Boolean(
      window.File &&
        window.Blob &&
        window.FormData &&
        window.URL &&
        canvas.getContext &&
        canvas.toBlob
    );
  }

  function setStatus(form, message) {
    const status = form.querySelector("[data-robot-photo-status]");
    if (status) status.textContent = message || "";
  }

  function setBusy(form, busy) {
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = busy;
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
        (blob) => {
          if (blob) resolve(blob);
          else reject(new Error("Could not encode image"));
        },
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
    return new File([blob], jpgName(file), {
      type: "image/jpeg",
      lastModified: Date.now(),
    });
  }

  async function submitEnhanced(form, file) {
    const formData = new FormData(form);
    formData.set("image", file, file.name);
    // redirect: "manual" stops fetch from silently following the view's 302.
    // Auto-following would issue a hidden GET that renders the page and drains
    // the queued Django flash messages before the user's real navigation, so
    // the success/error toast would never show. The upload view always
    // redirects back to this same robot page, so reloading re-runs that GET
    // with the messages still queued.
    await fetch(form.action, {
      method: "POST",
      body: formData,
      credentials: "same-origin",
      redirect: "manual",
    });
    window.location.reload();
  }

  function enhanceForm(form) {
    const input = form.querySelector("[data-robot-photo-input]");
    if (!input || !hasSupport()) return;

    form.addEventListener("submit", async (event) => {
      const file = input.files && input.files[0];
      if (!file) return;

      event.preventDefault();
      setBusy(form, true);
      setStatus(form, "Preparing photo…");

      let uploadFile = file;
      try {
        uploadFile = await optimizeFile(file);
      } catch (_error) {
        uploadFile = file;
      }

      setStatus(
        form,
        uploadFile === file ? "Uploading original photo…" : "Uploading optimized photo…"
      );

      try {
        await submitEnhanced(form, uploadFile);
      } catch (_error) {
        setBusy(form, false);
        setStatus(form, "Upload failed. Please try again.");
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach(enhanceForm);
  });
})();
