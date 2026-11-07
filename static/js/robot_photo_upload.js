// Robot photo upload. The original photo is sent unchanged and the server makes
// the thumbnail. Each form has a camera field and a file field; the chosen one is sent.
// A slot form submits as soon as a file is chosen. Only a photo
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
    // Two fields per form: the camera (capture) and a plain file picker. Whichever one
    // holds a file is the photo; choosing one clears the other.
    const inputs = [...form.querySelectorAll("[data-robot-photo-input]")];
    if (!inputs.length) return;
    const chosenInput = () => inputs.find((field) => field.files && field.files.length) || null;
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
      const input = chosenInput();
      const file = input && input.files[0];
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

    // "Take photo": the shared camera component (camera.js) hands the still back as the file of
    // the camera field; without camera access the file fields stay and one line says why.
    const takeBtn = form.querySelector("[data-camera-photo]");
    if (takeBtn) {
      const note = form.querySelector("[data-camera-reason]");
      if (window.RCJCamera && window.RCJCamera.supported()) {
        takeBtn.hidden = false;
        takeBtn.addEventListener("click", () => {
          window.RCJCamera.photo({
            fallback: "choose a file",
            onPhoto: (file) => {
              const transfer = new DataTransfer();
              transfer.items.add(file);
              inputs[0].files = transfer.files;
              inputs[0].dispatchEvent(new Event("change", { bubbles: true }));
            },
          });
        });
      } else if (note) {
        note.textContent =
          "No in-page camera: " + (window.RCJCamera ? window.RCJCamera.reason() : "this browser cannot open the camera.") + " Use the file fields.";
        note.hidden = false;
      }
    }
    if (isSlotForm) {
      // The slot form saves on file choice; the button stays as the no-JS fallback.
      if (button) button.hidden = true;
    }
    for (const field of inputs) {
      field.addEventListener("change", () => {
        if (!field.files || !field.files.length) return;
        for (const other of inputs) {
          if (other !== field) other.value = "";
        }
        if (isSlotForm) form.requestSubmit();
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("form[data-robot-photo-upload]").forEach(enhanceForm);
  });
})();
