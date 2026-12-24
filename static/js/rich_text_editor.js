/**
 * Rich-text editor for `textarea[data-rich-text]`, built on vendored Quill
 * (`static/js/quill.min.js` + `static/css/quill.snow.min.css`) -- not a
 * hand-rolled `contenteditable` widget. The source CMS's Document/Mail/
 * Reservation answer fields all used Quill (via `ngQuill`, see
 * `rcj-rescue-cms-1/public/javascripts/document/form.js`'s `NG_QUILL_CONFIG`
 * for the canonical toolbar this mirrors 1:1: bold/italic/underline/strike,
 * blockquote/code-block, headers 1-6, ordered/bullet lists, sub/
 * superscript, indent, direction, size, color/background, font, align,
 * clean, link). Every edit syncs `quill.root.innerHTML` back into the
 * original (visually hidden) textarea, so form submission/validation is
 * unchanged: no other code needs to know Quill is involved.
 *
 * Image upload is opt-in per textarea via `data-image-upload-url` +
 * `data-question-id` -- only Document Submission's "input" answers set
 * these (mirrors the source's own actual scope: `document/form.js` /
 * `document/review.js` are the only two source Quill instances with a
 * real `imageUpload` handler posting to a server endpoint; Mail/
 * Reservation's Quill instances share the same toolbar constant with an
 * "image" button present but no upload handler wired, so clicking it
 * fell through to Quill's stock behaviour of inlining a base64 data URI.
 * This port does not replicate that: unbounded base64 blobs baked into a
 * JSONField answer or an outbound email is a real footgun, not a feature
 * worth parity with -- textareas without both data attributes get a
 * toolbar with no image button at all).
 *
 * SECURITY: this file provides *editing affordance* only, not a security
 * boundary. A submitted value is only ever trusted after
 * core.richtext.sanitize_host_html / sanitize_answer_html runs
 * server-side -- see that module's docstring. Likewise every uploaded
 * image is re-validated server-side by
 * rescue.forms.RescueDocumentAnswerImageUploadForm regardless of what
 * this file accepts client-side.
 */
(function () {
  "use strict";

  // Register a custom Image blot that persists width/height/style
  // attributes on save/reload -- mirrors the source's own registration
  // in rcj-rescue-cms-1/views/document/form.pug ("Register custom Image
  // blot to support style and width persistence"). Stock Quill's Image
  // format only round-trips `src`/`alt`.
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

  // Matches NG_QUILL_CONFIG.modules.toolbar.container in the source
  // exactly (rcj-rescue-cms-1/public/javascripts/document/form.js).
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

  // Resize-if-oversized + re-encode as JPEG, mirroring
  // static/js/inspection_form.js's reduceToFit. GIFs are uploaded
  // as-is (a canvas round-trip would flatten animation) subject to the
  // same 5MB server-side cap as everything else.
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
      return fetch(uploadUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRFToken": window.rcj.csrf(), Accept: "application/json" },
        body: body,
      });
    }).then(function (res) {
      if (!res.ok) return res.json().then(function (data) {
        if (data.reason === "archived") throw new Error(gettext("Tournament is archived; uploads are locked."));
        throw new Error(data.error || gettext("Upload failed"));
      });
      return res.json();
    }).then(function (data) {
      quill.insertEmbed(range.index, "image", data.url, "user");
      quill.setSelection(range.index + 1, 0, "user");
    }).catch(function (err) {
      // A red box on the page, not a browser pop-up.
      var box = host.querySelector("[data-upload-error]");
      if (!box) {
        box = document.createElement("div");
        box.setAttribute("data-upload-error", "");
        box.setAttribute("role", "alert");
        box.className = "alert alert-danger py-1 px-2 mt-1 mb-1 small";
        host.insertBefore(box, quill.container.nextSibling);
      }
      box.textContent = err.message || gettext("Image upload failed.");
    }).finally(function () {
      var left = (Number(host.dataset.imageUploads) || 1) - 1;
      host.dataset.imageUploads = String(left);
      if (left === 0) host.removeAttribute("data-uploading");
    });
  }

  function pickAndUploadImage(quill, uploadUrl, questionId) {
    var input = document.createElement("input");
    input.type = "file";
    input.accept = "image/png,image/jpeg,image/gif,image/webp,image/bmp";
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
      imageButton.setAttribute("aria-label", gettext("Insert image"));
      imageButton.title = gettext("Insert image");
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

  // Quill names its buttons in English; the light toolbar's names follow the page's language.
  function translateToolbar(toolbar) {
    var names = {
      "bold": gettext("bold"),
      "italic": gettext("italic"),
      "list: ordered": gettext("list: ordered"),
      "list: bullet": gettext("list: bullet"),
      "link": gettext("link"),
    };
    toolbar.container.querySelectorAll("button[aria-label]").forEach(function (button) {
      var name = names[button.getAttribute("aria-label")];
      if (name) button.setAttribute("aria-label", name);
    });
  }

  // The words of Quill's link box are `content` in quill.snow.min.css: on a page in another
  // language the same selectors, later in the page, replace them.
  function translateLinkBox() {
    var tooltip = ".ql-snow .ql-tooltip";
    var css = [
      [tooltip + "::before", "Visit URL:", gettext("Visit URL:")], // not translated
      [tooltip + "[data-mode=link]::before", "Enter link:", gettext("Enter link:")], // not translated
      [tooltip + " a.ql-action::after", "Edit", pgettext("button", "Edit")], // not translated
      [tooltip + " a.ql-remove::before", "Remove", pgettext("button", "Remove")], // not translated
      [tooltip + ".ql-editing a.ql-action::after", "Save", pgettext("button", "Save")], // not translated
    ].filter(function (rule) {
      return rule[1] !== rule[2];
    }).map(function (rule) {
      return rule[0] + "{content:" + JSON.stringify(rule[2]) + "}";
    }).join("\n");
    if (!css) return;
    var style = document.createElement("style");
    style.textContent = css;
    document.head.appendChild(style);
  }

  function initOne(textarea) {
    var wrapper = document.createElement("div");
    wrapper.className = "rich-text-wrapper";
    textarea.insertAdjacentElement("afterend", wrapper);
    textarea.style.display = "none";

    var editorEl = document.createElement("div");
    wrapper.appendChild(editorEl);

    var uploadUrl = textarea.dataset.imageUploadUrl;
    var questionId = textarea.dataset.questionId;
    var toolbarOptions = (textarea.dataset.toolbar === "light" ? LIGHT_TOOLBAR : TEXT_TOOLBAR).slice();
    if (uploadUrl && questionId) {
      // Append the image button onto the same group as "link" -- matches
      // the source's `['link', 'image']` grouping exactly.
      toolbarOptions = toolbarOptions.slice(0, -1).concat([["link", "image"]]);
    }

    var quill = new Quill(editorEl, {
      theme: "snow",
      placeholder: textarea.dataset.placeholder || "",
      modules: { toolbar: toolbarOptions },
    });

    translateToolbar(quill.getModule("toolbar"));

    if (textarea.value) quill.clipboard.dangerouslyPasteHTML(textarea.value);
    // Other page scripts (the mail screen's template picker) set the text through this.
    textarea._quill = quill;

    if (uploadUrl && questionId) {
      wireImageUpload(quill, quill.getModule("toolbar"), uploadUrl, questionId);
    }

    // "Attach file" (item descriptions): the page sets `data-cabinet-picker-url` on the form.
    var pickerUrl = textarea.form && textarea.form.dataset.cabinetPickerUrl;
    if (textarea.dataset.cabinetPicker && pickerUrl && window.RCJCabinetPicker) {
      var group = document.createElement("span");
      group.className = "ql-formats";
      var attach = document.createElement("button");
      attach.type = "button";
      attach.textContent = "Attach file"; // not translated
      attach.className = "ql-attach-file";
      attach.style.width = "auto";
      group.appendChild(attach);
      quill.getModule("toolbar").container.appendChild(group);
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

  function init() {
    var editors = document.querySelectorAll("textarea[data-rich-text]");
    if (editors.length) translateLinkBox();
    editors.forEach(initOne);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
