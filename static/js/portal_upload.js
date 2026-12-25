/**
 * File questions on the team portal's document form: choose a file, press Upload, watch the
 * progress bar, then see each uploaded file (name, size, a preview for pictures and videos)
 * with Remove. A question that takes one file shows Replace instead of a second picker; one that
 * takes several keeps the picker until the maximum is reached. The format and size are checked
 * here before anything is sent (the server checks again). Each widget reports whether its
 * question is answered (at least one file) with a bubbling `portal:answered` event, which
 * portal_form.js turns into the outline's tick and count. The markup of a file in the list
 * mirrors templates/portal/_upload_file.html.
 */
(function () {
  "use strict";

  function formatBytes(n) {
    if (n < 1024) return n + " bytes";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  // An archived tournament takes no more changes: lock the whole page.
  function archived() {
    if (window.portalForm) window.portalForm.close("The tournament is archived.");
  }

  function init(widget) {
    var card = widget.closest("[data-question]");
    var questionId = card.dataset.questionId;
    var accepted = widget.dataset.accept.toLowerCase().split(",").filter(Boolean);
    var maxBytes = parseInt(widget.dataset.maxBytes, 10);
    var maxFiles = parseInt(widget.dataset.maxFiles, 10) || 1;
    var list = widget.querySelector("[data-file-list]");
    var replacing = false;
    var picker = widget.querySelector("[data-file-picker]");
    var input = widget.querySelector("[data-file-input]");
    var uploadButton = widget.querySelector('[data-act="upload"]');
    var cancelButton = widget.querySelector('[data-act="cancel"]');
    var progress = widget.querySelector("[data-file-progress]");
    var bar = progress.querySelector(".progress-bar");
    var note = card.querySelector("[data-note]");

    function showError(message) {
      note.className = "portal-note alert alert-danger";
      note.textContent = message;
      note.hidden = false;
    }

    function clearError() {
      note.hidden = true;
    }

    function answered(isAnswered) {
      widget.dispatchEvent(new CustomEvent("portal:answered", {
        bubbles: true, detail: { answered: isAnswered },
      }));
    }

    function count() {
      return list.children.length;
    }

    // The picker shows while there is room, or while Replace is open.
    function sync() {
      picker.hidden = !replacing && count() >= maxFiles;
      cancelButton.hidden = !replacing;
      progress.hidden = true;
      input.value = "";
      uploadButton.disabled = true;
    }

    var el = rcj.el;

    function button(act, label, className, name) {
      return el("button", { type: "button", class: "btn btn-sm " + className, "data-act": act, "aria-label": name && label + " " + name }, label);
    }

    function fileItem(data) {
      return el("li", { class: "portal-file", "data-file": true, "data-file-id": data.id },
        data.kind === "image" && el("a", { class: "portal-file-preview", href: data.view_url, target: "_blank", rel: "noopener", "aria-label": "Open " + data.name },
          el("img", { src: data.view_url, alt: "" })),
        data.kind === "video" && el("video", { class: "portal-file-preview", controls: true, preload: "metadata", src: data.view_url }),
        el("div", { class: "portal-file-meta" },
          el("a", { href: data.url }, data.name),
          data.size ? el("span", { class: "muted" }, formatBytes(data.size)) : null,
          maxFiles === 1 && button("replace", "Replace", "btn-outline-secondary"),
          button("remove", "Remove", "btn-outline-danger", data.name)));
    }

    function check(file) {
      var name = file.name.toLowerCase();
      var dot = name.lastIndexOf(".");
      var ext = dot === -1 ? "" : name.slice(dot);
      if (accepted.length && accepted.indexOf(ext) === -1) {
        return "This file type is not accepted. Choose a " + accepted.join(", ") + " file.";
      }
      if (file.size > maxBytes) {
        return "This file is too large (" + formatBytes(file.size) + "). The limit is " + formatBytes(maxBytes) + ".";
      }
      return "";
    }

    input.addEventListener("change", function () {
      clearError();
      var file = input.files && input.files[0];
      if (!file) {
        uploadButton.disabled = true;
        return;
      }
      var problem = check(file);
      if (problem) {
        showError(problem);
        input.value = "";
        uploadButton.disabled = true;
        return;
      }
      uploadButton.disabled = false;
    });

    function setBusy(busy) {
      if (busy) widget.setAttribute("data-uploading", "");
      else widget.removeAttribute("data-uploading");
      input.disabled = busy;
      uploadButton.disabled = busy;
      cancelButton.disabled = busy;
    }

    function upload() {
      var file = input.files && input.files[0];
      if (!file) return;
      clearError();
      var body = new FormData();
      body.append("question_id", questionId);
      body.append("file", file, file.name);
      var xhr = new XMLHttpRequest();
      xhr.open("POST", widget.dataset.uploadUrl);
      xhr.setRequestHeader("X-CSRFToken", rcj.csrf());
      xhr.setRequestHeader("Accept", "application/json");
      xhr.upload.addEventListener("progress", function (e) {
        if (!e.lengthComputable) return;
        var pct = Math.round((e.loaded / e.total) * 100);
        bar.style.width = pct + "%";
        bar.setAttribute("aria-valuenow", pct);
        bar.textContent = pct + "%";
      });
      xhr.addEventListener("load", function () {
        var data = {};
        try { data = JSON.parse(xhr.responseText); } catch (e) { /* not JSON: a proxy page */ }
        setBusy(false);
        if (xhr.status === 200 && !data.name) {
          // A sign-in page, not our answer: the session ended and XHR followed the redirect.
          progress.hidden = true;
          showError("Your session ended. Sign in again, then upload the file again.");
        } else if (xhr.status === 200) {
          // A question of one file has the server replace it: the list holds the new one only.
          if (maxFiles === 1) list.replaceChildren();
          list.appendChild(fileItem(data));
          replacing = false;
          sync();
          answered(true);
        } else if (xhr.status === 423) {
          progress.hidden = true;
          archived();
        } else {
          progress.hidden = true;
          showError(data.error || "The upload failed. Try again.");
        }
      });
      xhr.addEventListener("error", function () {
        setBusy(false);
        progress.hidden = true;
        showError("The upload failed. Check your connection and try again.");
      });
      bar.style.width = "0%";
      bar.textContent = "0%";
      progress.hidden = false;
      setBusy(true);
      xhr.send(body);
    }

    function remove(item) {
      clearError();
      rcj.api.post(widget.dataset.removeUrl, { question_id: questionId, file_id: Number(item.dataset.fileId) }).then(function (res) {
        if (res.status === 200) {
          item.remove();
          replacing = false;
          sync();
          answered(count() > 0);
        } else if (res.status === 423) {
          archived();
        } else if (res.status === 401) {
          showError("Your session ended. Sign in again, then remove the file again.");
        } else if (!res.status) {
          showError("The file could not be removed. Check your connection and try again.");
        } else {
          showError(res.body.error || "The file could not be removed.");
        }
      });
    }

    widget.addEventListener("click", function (e) {
      var button = e.target.closest("[data-act]");
      if (!button) return;
      var act = button.dataset.act;
      if (act === "upload") upload();
      else if (act === "replace") { replacing = true; sync(); }
      else if (act === "cancel") { clearError(); replacing = false; sync(); }
      else if (act === "remove") remove(button.closest("[data-file]"));
    });
  }

  rcj.ready(function () { document.querySelectorAll("[data-widget=upload]").forEach(init); });
})();
