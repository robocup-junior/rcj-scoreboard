/**
 * Rich-text editor for `textarea[data-rich-text]`, built on vendored Quill (`quill.min.js`,
 * `quill.snow.min.css`). Every edit goes back into the hidden textarea, so a form posts and is
 * checked as if Quill were not there. `data-toolbar="light"` shows a short toolbar.
 *
 * Images can be uploaded only with `data-image-upload-url` and `data-question-id`; without both
 * there is no image button, because Quill would put the image into the text as base64.
 *
 * SECURITY: this is no security boundary. A value counts only after core.richtext
 * (sanitize_host_html, sanitize_answer_html) cleaned it on the server, and the server checks every
 * uploaded image again.
 */
(function () {
  "use strict";

  // Quill's own Image format keeps only `src` and `alt` when a text is loaded again; this one also
  // keeps the size and style.
  if (window.Quill) {
    var ImageFormat = Quill.import("formats/image");
    var PERSISTED_IMAGE_ATTRS = ["style", "width", "height"];

    class CustomImage extends ImageFormat {
      static formats(domNode) {
        var formats = {};
        PERSISTED_IMAGE_ATTRS.forEach(function (attr) {
          if (domNode.hasAttribute(attr)) formats[attr] = domNode.getAttribute(attr);
        });
        return formats;
      }

      format(name, value) {
        if (PERSISTED_IMAGE_ATTRS.indexOf(name) > -1) {
          if (value) {
            this.domNode.setAttribute(name, value);
          } else {
            this.domNode.removeAttribute(name);
          }
        } else {
          super.format(name, value);
        }
      }
    }
    Quill.register(CustomImage, true);
  }

  var TEXT_TOOLBAR = [
    ["bold", "italic", "underline", "strike"],
    ["blockquote", "code-block"],
    [{ header: 1 }, { header: 2 }],
    [{ list: "ordered" }, { list: "bullet" }],
    [{ script: "sub" }, { script: "super" }],
    [{ indent: "-1" }, { indent: "+1" }],
    [{ direction: "rtl" }],
    [{ size: ["small", false, "large", "huge"] }],
    [{ header: [1, 2, 3, 4, 5, 6, false] }],
    [{ color: [] }, { background: [] }],
    [{ font: [] }],
    [{ align: [] }],
    ["clean"],
    ["link"],
  ];

  // The team portal's answer fields (`data-toolbar="light"`): the few things a team needs.
  var LIGHT_TOOLBAR = [
    ["bold", "italic"],
    [{ list: "ordered" }, { list: "bullet" }],
    ["link"],
  ];

  var MAX_EDGE = 1600;
  var JPEG_QUALITY = 0.8;

  // A large image is made smaller and sent as JPEG; a GIF goes as it is, or it would lose its
  // animation.
  function compressImageIfNeeded(file) {
    if (file.type === "image/gif" || !window.createImageBitmap) {
      return Promise.resolve(file);
    }
    return createImageBitmap(file).then(function (bitmap) {
      var scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height));
      if (scale >= 1) return file;
      var canvas = document.createElement("canvas");
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      var ctx = canvas.getContext("2d");
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      return new Promise(function (resolve) {
        canvas.toBlob(
          function (blob) {
            resolve(blob ? new File([blob], jpgName(file.name), { type: "image/jpeg" }) : file);
          },
          "image/jpeg",
          JPEG_QUALITY
        );
      });
    }).catch(function () {
      return file;
    });
  }

  function jpgName(name) {
    return (name || "image").replace(/\.[^.]+$/, "") + ".jpg";
  }

  function uploadImage(quill, file, uploadUrl, questionId) {
    var range = quill.getSelection(true);
    // Marked while it runs, like a file upload: the portal's Submit and page-leave checks wait.
    // Counted, so a second image dropped at once keeps the mark until both are done.
    var host = quill.container.parentNode;
    host.dataset.imageUploads = String((Number(host.dataset.imageUploads) || 0) + 1);
    host.setAttribute("data-uploading", "");
    compressImageIfNeeded(file).then(function (optimized) {
      var body = new FormData();
      body.append("file", optimized, optimized.name);
      body.append("question_id", questionId);
      return rcj.api.post(uploadUrl, body);
    }).then(function (answer) {
      if (answer.kind === "archived") throw new Error("Tournament is archived; uploads are locked.");
      if (!answer.ok) throw new Error(answer.message);
      quill.insertEmbed(range.index, "image", answer.body.url, "user");
      quill.setSelection(range.index + 1, 0, "user");
    }).catch(function (err) {
      // A red box on the page, not a browser pop-up.
      var box = host.querySelector("[data-upload-error]");
      if (!box) {
        box = rcj.el("div", { class: "alert alert-danger py-1 px-2 mt-1 mb-1 small", role: "alert", "data-upload-error": true });
        host.insertBefore(box, quill.container.nextSibling);
      }
      box.textContent = err.message || "Image upload failed.";
    }).finally(function () {
      var left = (Number(host.dataset.imageUploads) || 1) - 1;
      host.dataset.imageUploads = String(left);
      if (left === 0) host.removeAttribute("data-uploading");
    });
  }

  function pickAndUploadImage(quill, uploadUrl, questionId) {
    var input = rcj.el("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp,image/bmp" });
    input.addEventListener("change", function () {
      if (input.files && input.files[0]) uploadImage(quill, input.files[0], uploadUrl, questionId);
    });
    input.click();
  }

  function wireImageUpload(quill, toolbar, uploadUrl, questionId) {
    toolbar.addHandler("image", function () {
      pickAndUploadImage(quill, uploadUrl, questionId);
    });
    var imageButton = toolbar.container.querySelector("button.ql-image");
    if (imageButton) {
      imageButton.setAttribute("aria-label", "Insert image");
      imageButton.title = "Insert image";
    }
    quill.root.addEventListener("paste", function (e) {
      var items = (e.clipboardData || {}).items || [];
      for (var i = 0; i < items.length; i++) {
        if (items[i].type.indexOf("image/") === 0) {
          var file = items[i].getAsFile();
          if (file) {
            e.preventDefault();
            uploadImage(quill, file, uploadUrl, questionId);
          }
        }
      }
    });
    quill.root.addEventListener("drop", function (e) {
      var files = (e.dataTransfer || {}).files || [];
      for (var i = 0; i < files.length; i++) {
        if (files[i].type.indexOf("image/") === 0) {
          e.preventDefault();
          uploadImage(quill, files[i], uploadUrl, questionId);
        }
      }
    });
  }

  function initOne(textarea) {
    var editorEl = rcj.el("div");
    textarea.insertAdjacentElement("afterend", rcj.el("div", { class: "rich-text-wrapper" }, editorEl));
    textarea.style.display = "none";

    var uploadUrl = textarea.dataset.imageUploadUrl;
    var questionId = textarea.dataset.questionId;
    var toolbarOptions = (textarea.dataset.toolbar === "light" ? LIGHT_TOOLBAR : TEXT_TOOLBAR).slice();
    if (uploadUrl && questionId) {
      toolbarOptions = toolbarOptions.slice(0, -1).concat([["link", "image"]]);
    }

    var quill = new Quill(editorEl, {
      theme: "snow",
      placeholder: textarea.dataset.placeholder || "",
      modules: { toolbar: toolbarOptions },
    });

    if (textarea.value) quill.clipboard.dangerouslyPasteHTML(textarea.value);
    // Other page scripts (the mail screen's template picker) set the text through this.
    textarea._quill = quill;

    if (uploadUrl && questionId) {
      wireImageUpload(quill, quill.getModule("toolbar"), uploadUrl, questionId);
    }

    // "Attach file" (item descriptions): the page sets `data-cabinet-picker-url` on the form.
    var pickerUrl = textarea.form && textarea.form.dataset.cabinetPickerUrl;
    if (textarea.dataset.cabinetPicker && pickerUrl && window.RCJCabinetPicker) {
      var attach = rcj.el("button", { type: "button", class: "ql-attach-file", style: "width: auto" }, "Attach file");
      quill.getModule("toolbar").container.appendChild(rcj.el("span", { class: "ql-formats" }, attach));
      attach.addEventListener("click", function () {
        var range = quill.getSelection(true);
        window.RCJCabinetPicker.open(pickerUrl, function (file) {
          // A relative placeholder: it survives the server's sanitizer and the team page
          // swaps it for the team's download link.
          quill.insertText(range.index, file.name, "link", "/cabinet-file/" + file.id + "/", "user");
        });
      });
    }

    quill.on("text-change", function () {
      textarea.value = quill.root.innerHTML === "<p><br></p>" ? "" : quill.root.innerHTML;
      textarea.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  rcj.ready(function () { document.querySelectorAll("textarea[data-rich-text]").forEach(initOne); });
})();
