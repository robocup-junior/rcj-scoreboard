// The edit page of a calendar item: Cancel, Reinstate and Delete (W3-A17). Each asks in the one
// dialog (rcj.dialog) and then sends a command (rcj.command: the four answers). The buttons are
// plain links and a form, so without JavaScript they use the old confirmation page and posts.
(function () {
  function init() {
  "use strict";
  var box = document.querySelector("[data-item-box]");
  if (!box || !window.rcj) return;

  var TEXT = {
    cancel: { title: "Cancel this calendar item", action: "Cancel the calendar item", warning: "cancelWarning" },
    reinstate: { title: "Reinstate this calendar item", action: "Reinstate the calendar item", warning: "reinstateWarning" },
    delete: { title: "Delete this calendar item", action: "Delete the calendar item", warning: "deleteWarning", danger: true },
  };
  var cancelBtn = box.querySelector('a[data-item-cmd="cancel"]');
  var reinstateForm = box.querySelector('form[data-item-cmd="reinstate"]');

  function ask(cmd, opener) {
    var t = TEXT[cmd];
    var foreign = box.dataset.foreign;
    var ticks = foreign
      ? [{ key: "leagues", required: true, label: t.action + " anyway" }]
      : [];
    var body = [box.dataset.lead, box.dataset[t.warning]];
    if (foreign) body.push("This calendar item touches " + foreign + ", whose schedule you may not edit.");
    return window.rcj.dialog.ask({
      title: t.title + ": " + box.dataset.name,
      body: body,
      action: t.action,
      danger: !!t.danger,
      ticks: ticks,
      anchor: opener,
    });
  }

  function show(node, visible) { node.hidden = !visible; }

  function run(cmd, opener) {
    ask(cmd, opener).then(function (answer) {
      if (!answer.ok) return;
      var url = (cmd === "reinstate" ? reinstateForm : box.querySelector('[data-item-cmd="' + cmd + '"]')).dataset.url;
      var payload = { token: box.dataset.token };
      if (answer.ticks.leagues) payload.confirm_leagues = true;
      window.rcj.command(url, payload).then(function (res) {
        if (res.cancelled) return;
        if (!res.ok) {
          window.rcj.dialog.info({ title: res.stale ? "Changed meanwhile" : "That did not work", body: res.message || "Nothing was changed.", action: res.stale ? "Reload" : "OK" })
            .then(function () { if (res.stale) location.reload(); });
          return;
        }
        if (cmd === "delete") { location.assign(res.state.next); return; } // the calendar shows the message
        box.dataset.token = res.state.item.token;
        var cancelled = !!(res.state.item && res.state.item.cancelled);
        show(cancelBtn, !cancelled);
        show(reinstateForm, cancelled);
        var line = document.querySelector("[data-status-cancelled]");
        if (line) show(line, cancelled);
        window.rcj.toast(res.message, { level: "success" });
        // focus moves to the replacement button
        (cancelled ? reinstateForm.querySelector("button") : cancelBtn).focus();
        if (window.RCJCalendar && window.RCJCalendar.reload) window.RCJCalendar.reload();
      });
    });
  }

  box.addEventListener("click", function (event) {
    var link = event.target.closest('a[data-item-cmd]');
    if (!link) return;
    event.preventDefault();
    run(link.dataset.itemCmd, link);
  });
  box.addEventListener("submit", function (event) {
    var form = event.target.closest("form[data-item-cmd]");
    if (!form) return;
    event.preventDefault();
    run("reinstate", form.querySelector("button"));
  });
  }
  if (document.readyState === "loading" || !window.rcj) document.addEventListener("DOMContentLoaded", init); else init();
})();
