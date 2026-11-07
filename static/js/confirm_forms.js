// Asks before a form marked data-confirm is submitted (rotating or turning off a join link
// breaks printed QR codes; declining a request mails the person; a replace says what it
// replaces). Loaded on every page by base.html, so no page can ship such a form unguarded.
// The question is an in-page dialog, never a native browser popup. Without JS the form
// submits directly.
(function () {
  "use strict";
  var approved = new WeakSet();

  function ask(message, onYes, yesLabel) {
    var dialog = document.createElement("dialog");
    dialog.className = "confirm-dialog";
    dialog.setAttribute("role", "alertdialog");
    dialog.setAttribute("aria-label", "Please confirm");
    var box = document.createElement("div");
    box.className = "confirm-dialog-box";
    var text = document.createElement("p");
    text.textContent = message;
    var row = document.createElement("div");
    row.className = "d-flex gap-2";
    var yes = document.createElement("button");
    yes.type = "button";
    yes.className = "btn btn-primary";
    yes.textContent = yesLabel || "Yes, go ahead";
    var no = document.createElement("button");
    no.type = "button";
    no.className = "btn btn-outline-secondary";
    no.textContent = "Cancel";
    row.appendChild(yes);
    row.appendChild(no);
    box.appendChild(text);
    box.appendChild(row);
    dialog.appendChild(box);
    var style = document.createElement("style");
    style.textContent =
      ".confirm-dialog{border:0;padding:0;background:transparent;max-width:none}" +
      ".confirm-dialog::backdrop{background:rgba(0,0,0,.45)}" +
      ".confirm-dialog-box{background:var(--bs-body-bg,#fff);color:var(--bs-body-color,inherit);" +
      "padding:1.25rem 1.5rem;border-radius:.5rem;max-width:32rem;width:calc(100vw - 2rem);" +
      "box-shadow:0 .5rem 2rem rgba(0,0,0,.3)}";
    dialog.appendChild(style);
    document.body.appendChild(dialog);
    function close() {
      dialog.close();
      dialog.remove();
    }
    yes.addEventListener("click", function () {
      close();
      onYes();
    });
    no.addEventListener("click", close);
    dialog.addEventListener("cancel", function () {
      dialog.remove();
    });
    dialog.showModal();
    no.focus();
  }

  // For scripts that act without a form (the calendar's publish button, the volunteer role
  // ticks, the mail composer). rcjConfirm(message, onYes, yesLabel): yesLabel names the action.
  window.rcjConfirm = ask;

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (approved.has(form)) {
      approved.delete(form);
      return;
    }
    // A button can ask on its own (data-confirm-button), for one action of a bigger form.
    var button = e.submitter;
    var message = null;
    var label = null;
    if (button && button.hasAttribute("data-confirm-button")) {
      message = button.getAttribute("data-confirm-button");
      label = button.getAttribute("data-confirm-label");
    } else {
      var marked = form.closest && form.closest("form[data-confirm]");
      if (marked) {
        message = marked.getAttribute("data-confirm");
        label = marked.getAttribute("data-confirm-label");
      }
    }
    if (message === null) return;
    e.preventDefault();
    ask(message, function () {
      approved.add(form);
      if (form.requestSubmit) form.requestSubmit(button || undefined);
      else form.submit();
    }, label);
  });
})();
