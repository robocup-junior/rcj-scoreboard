// Robot photo upload. The original photo is sent unchanged and the server makes
// the thumbnail. A slot form submits as soon as a file is chosen. Only a photo
// over the server's limit (data-max-bytes) is downscaled here, so the upload
// still works; the server then says that a reduced copy was saved.
(() => {
  "use strict";

  const MIN_EDGE = 1200;
  const JPEG_QUALITY = 0.85;

  function canReduce() {
    const canvas = document.createElement("canvas");
    return Boolean(
      window.DataTransfer && window.File && canvas.getContext && canvas.toBlob && window.createImageBitmap
    );
  }

  function toBlob(canvas, quality) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(
        (blob) => (blob ? resolve(blob) : reject(new Error("Could not encode image"))),
        "image/jpeg",
        quality
      );
    });
  }

  // Shrink until the JPEG fits under maxBytes (about 10% headroom for the form fields).
  async function reduceToFit(file, maxBytes) {
    const decoded = await window.createImageBitmap(file, { imageOrientation: "from-image" });
    let edge = Math.min(Math.max(decoded.width, decoded.height), 4000);
    for (;;) {
      const scale = Math.min(1, edge / Math.max(decoded.width, decoded.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(decoded.width * scale));
      canvas.height = Math.max(1, Math.round(decoded.height * scale));
      const context = canvas.getContext("2d", { alpha: false });
      context.fillStyle = "#fff";
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(decoded, 0, 0, canvas.width, canvas.height);
      const blob = await toBlob(canvas, JPEG_QUALITY);
      if (blob.size <= maxBytes * 0.9 || edge <= MIN_EDGE) {
        if (decoded.close) decoded.close();
        const base = (file.name || "robot-photo").replace(/\.[^.]*$/, "") || "robot-photo";
        return new File([blob], `${base}.jpg`, { type: "image/jpeg", lastModified: Date.now() });
      }
      edge = Math.round(edge * 0.8);
    }
  }

  function enhanceForm(form) {
    const input = form.querySelector("[data-robot-photo-input]");
    if (!input) return;
    const status = form.querySelector("[data-robot-photo-status]");
    const button = form.querySelector('button[type="submit"]');
    const maxBytes = Number(form.dataset.maxBytes) || 0;
    const maxMb = form.dataset.maxMb || "";
    const setStatus = (message) => {
      if (status) status.textContent = message;
    };
    const isSlotForm = form.classList.contains("photo-slot-form");
    let submitting = false;

    form.addEventListener("submit", async (event) => {
      if (submitting) return;
      const file = input.files && input.files[0];
      if (!file) {
        event.preventDefault();
        setStatus("Choose a photo first.");
        return;
      }
      submitting = true;
      if (button) button.disabled = true;
      if (maxBytes && file.size > maxBytes && canReduce()) {
        event.preventDefault();
        setStatus(`Photo was over ${maxMb} MB; uploading a reduced copy…`);
        try {
          const reduced = await reduceToFit(file, maxBytes);
          const transfer = new DataTransfer();
          transfer.items.add(reduced);
          input.files = transfer.files;
          const flag = document.createElement("input");
          flag.type = "hidden";
          flag.name = "reduced";
          flag.value = "1";
          form.appendChild(flag);
        } catch (_error) {
          // Fall through and send the original; the server reports "too large".
        }
        form.submit();
        return;
      }
      setStatus("Uploading photo…");
    });

    if (isSlotForm) {
      // The slot form saves on file choice; the button stays as the no-JS fallback.
      if (button) button.hidden = true;
      input.addEventListener("change", () => {
        if (input.files && input.files.length) form.requestSubmit();
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach(enhanceForm);
  });
})();
