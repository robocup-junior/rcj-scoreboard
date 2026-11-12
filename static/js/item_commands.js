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

  // The state of the item as the server last said it. The answers (ok and stale) go in through
  // store.applyState; the screen follows it in place, so what is typed in the form above stays.
  var store = window.rcj.store({ data: { item: { token: box.dataset.token, cancelled: !reinstateForm.hidden } } });
  var focusAfter = false;
  store.subscribe(function (s) {
    var item = s.data && s.data.item;
    if (!item) return;
    box.dataset.token = item.token;
    show(cancelBtn, !item.cancelled);
    show(reinstateForm, item.cancelled);
    var line = document.querySelector("[data-status-line]");
    if (line && s.data.status_html) line.outerHTML = s.data.status_html;
    if (focusAfter) (item.cancelled ? reinstateForm.querySelector("button") : cancelBtn).focus();
  });

  function run(cmd, opener) {
    ask(cmd, opener).then(function (answer) {
      if (!answer.ok) return;
      var url = (cmd === "reinstate" ? reinstateForm : box.querySelector('[data-item-cmd="' + cmd + '"]')).dataset.url;
      var payload = {};
      if (answer.ticks.leagues) payload.confirm_leagues = true;
      focusAfter = true;
      window.rcj.command(url, payload, { store: store, token: function (d) { return d.item.token; } }).then(function (res) {
        focusAfter = false;
        if (res.cancelled || !res.ok) return; // rcj.command showed the message; the form keeps its draft
        if (cmd === "delete") { location.assign(res.state.next); return; } // the calendar shows the message
        window.rcj.toast(res.message, { level: "success" });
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
