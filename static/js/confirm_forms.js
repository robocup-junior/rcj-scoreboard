// Asks before a form marked data-confirm is submitted (rotating or turning off a join link
// breaks printed QR codes; declining a request mails the person; a replace says what it
// replaces). Loaded on every page by base.html, so no page can ship such a form unguarded.
// The question is the one shared dialog (rcj.dialog in rcj.js), never a native browser popup.
// Without JS the form submits directly. The hook:
//   <form data-confirm="Delete the draft?" data-confirm-label="Delete the draft" data-confirm-danger>
// data-confirm-action is the same as data-confirm-label; data-confirm-danger makes the action red.
// A button can ask on its own (data-confirm-button, data-confirm-label, data-confirm-danger).
(function () {
  "use strict";
  var approved = new WeakSet();

  // For scripts that act without a form. rcjConfirm(message, onYes, yesLabel, options): yesLabel
  // names the action; options {danger, title, anchor} go to rcj.dialog.confirm.
  window.rcjConfirm = function (message, onYes, yesLabel, options) {
    window.rcj.dialog.confirm(Object.assign({ body: message, action: yesLabel }, options)).then(function (ok) {
      if (ok) onYes();
    });
  };

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (approved.has(form)) {
      approved.delete(form);
      return;
    }
    if (!window.rcj || !window.rcj.dialog) return; // no helper: the form submits, as without JS
    var button = e.submitter;
    var source = null;
    var message = null;
    if (button && button.hasAttribute("data-confirm-button")) {
      source = button;
      message = button.getAttribute("data-confirm-button");
    } else {
      var marked = form.closest && form.closest("form[data-confirm]");
      if (marked) {
        source = marked;
        message = marked.getAttribute("data-confirm");
      }
    }
    if (message === null) return;
    var yesLabel = source.getAttribute("data-confirm-label") || source.getAttribute("data-confirm-action");
    e.preventDefault();
    window.rcj.dialog
      .confirm({
        body: message,
        action: yesLabel,
        danger: source.hasAttribute("data-confirm-danger"),
        anchor: button || form,
      })
      .then(function (ok) {
        if (!ok) return;
        approved.add(form);
        if (form.requestSubmit) form.requestSubmit(button || undefined);
        else form.submit();
      });
  }, true); // Ask before the bubbling rcj.form keep-place handler can submit.
})();
