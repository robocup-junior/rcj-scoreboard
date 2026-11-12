/**
 * Cabinet picker for the item description editor ("Attach file").
 *
 * `RCJCabinetPicker.open(url, onPick)` shows a <dialog> listing the Cabinet folders of the
 * item's scope (GET `url` returns `{folders: [{key, label, can_upload, files: [{id, name,
 * size}]}]}`), lets the host upload into a folder (POST `url`, multipart `folder` + `file`)
 * and calls `onPick({id, name})` for the chosen file. It writes no HTML into the editor
 * itself: the caller inserts the link, the server sanitizes and resolves it.
 */
(function () {
  "use strict";

  function cookie(name) {
    var match = document.cookie.match("(^|;)\\s*" + name + "=([^;]+)");
    return match ? decodeURIComponent(match[2]) : "";
  }

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      node.setAttribute(key, attrs[key]);
    });
    if (text) node.textContent = text;
    return node;
  }

  function size(bytes) {
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
    return (bytes / 1024 / 1024).toFixed(1) + " MB";
  }

  function open(url, onPick) {
    var dialog = el("dialog", { class: "cabinet-picker", "aria-label": "Attach a file from the Cabinet" });
    var body = el("div", { class: "p-3" });
    var message = el("p", { class: "text-danger", role: "alert" });
    dialog.appendChild(body);
    document.body.appendChild(dialog);
    dialog.addEventListener("close", function () {
      dialog.remove();
    });

    function render(data) {
      body.textContent = "";
      body.appendChild(el("h2", { class: "h5" }, "Attach a file from the Cabinet"));
      body.appendChild(message);
      data.folders.forEach(function (folder) {
        var section = el("section", { class: "mb-3" });
        section.appendChild(el("h3", { class: "h6" }, folder.label));
        if (!folder.files.length) section.appendChild(el("p", { class: "muted" }, "No files yet."));
        var list = el("ul", { class: "list-unstyled" });
        folder.files.forEach(function (file) {
          var item = el("li");
          var button = el("button", { type: "button", class: "btn btn-sm btn-outline-secondary" }, file.name);
          button.addEventListener("click", function () {
            onPick({ id: file.id, name: file.name });
            dialog.close();
          });
          item.appendChild(button);
          item.appendChild(el("span", { class: "muted" }, " " + size(file.size)));
          list.appendChild(item);
        });
        section.appendChild(list);
        if (folder.can_upload) {
          var input = el("input", { type: "file", "aria-label": "File to upload to " + folder.label });
          var upload = el("button", { type: "button", class: "btn btn-sm btn-primary" }, "Upload and attach");
          upload.addEventListener("click", function () {
            if (!input.files.length) return;
            var form = new FormData();
            form.append("folder", folder.key);
            form.append("file", input.files[0]);
            fetch(url, { method: "POST", body: form, headers: { "X-CSRFToken": cookie("csrftoken") }, credentials: "same-origin" })
              .then(function (res) {
                return res.json().then(function (json) {
                  if (!res.ok) throw new Error(json.error || "Upload failed.");
                  return json;
                });
              })
              .then(function (file) {
                onPick({ id: file.id, name: file.name });
                dialog.close();
              })
              .catch(function (err) {
                message.textContent = err.message;
              });
          });
          section.appendChild(input);
          section.appendChild(upload);
        }
        body.appendChild(section);
      });
      var close = el("button", { type: "button", class: "btn btn-outline-secondary" }, "Cancel");
      close.addEventListener("click", function () {
        dialog.close();
      });
      body.appendChild(close);
    }

    fetch(url, { credentials: "same-origin" })
      .then(function (res) {
        return res.json();
      })
      .then(render);
    dialog.showModal();
  }

  window.RCJCabinetPicker = { open: open };
})();
