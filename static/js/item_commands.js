// The calendar item page: Cancel, Reinstate and Delete in its action row. Each asks in the one
// dialog (rcj.dialog) and then sends a command (rcj.command: the four answers). The buttons are
// plain links and a submit button of a small form, so they also work without JavaScript.
(function () {
  "use strict";
  var box = document.querySelector("[data-item-box]");
  if (!box) return;

  var TEXT = {
    cancel: { title: "Cancel this calendar item", action: "Cancel the calendar item", warning: "cancelWarning" },
    reinstate: { title: "Reinstate this calendar item", action: "Reinstate the calendar item", warning: "reinstateWarning" },
    delete: { title: "Delete this calendar item", action: "Delete the calendar item", warning: "deleteWarning", danger: true },
  };
  var cancelBtn = box.querySelector('[data-item-cmd="cancel"]');
  var reinstateBtn = box.querySelector('[data-item-cmd="reinstate"]');

  function ask(cmd, opener) {
    var t = TEXT[cmd];
    var foreign = box.dataset.foreign;
    var ticks = foreign
      ? [{ key: "leagues", required: true, label: t.action + " anyway" }]
      : [];
    var body = [box.dataset.lead, box.dataset[t.warning]];
    if (foreign) body.push("This calendar item touches " + foreign + ", whose schedule you may not edit.");
    return rcj.dialog.ask({
      title: t.title + ": " + box.dataset.name,
      body: body,
      action: t.action,
      danger: !!t.danger,
      ticks: ticks,
      anchor: opener,
    });
  }

  function show(node, visible) { node.hidden = !visible; }

  // The publish state the status line now says: the title's pill and the Publish and Unpublish
  // buttons follow (the line carries the state, its words and its pill colour).
  function followState() {
    var line = document.querySelector("[data-status-line]");
    if (!line) return;
    var state = line.dataset.state;
    var pill = document.querySelector("[data-state-badge] [data-publish-state]");
    if (pill) {
      pill.textContent = line.dataset.label;
      pill.className = "pill " + line.dataset.tone;
      pill.dataset.publishState = state;
    }
    var publish = box.querySelector("[data-item-publish]");
    if (publish) {
      publish.hidden = state === "published";
      publish.textContent = state === "changed" ? "Publish the change" : "Publish";
    }
    var takeBack = box.querySelector("[data-item-take-back]");
    if (takeBack) takeBack.hidden = state === "draft";
  }

  // The screen follows the item's state from the answer in place, so what is typed in the form stays.
  function follow(state) {
    var item = state.item;
    if (!item) return;
    box.dataset.token = item.token;
    var takeBackToken = document.querySelector("#item-take-back [data-item-token]");
    if (takeBackToken) takeBackToken.value = item.token; // Unpublish posts the latest token
    show(cancelBtn, !item.cancelled);
    show(reinstateBtn, item.cancelled);
    var line = document.querySelector("[data-status-line]");
    if (line && state.status_html) { line.outerHTML = state.status_html; followState(); }
    (item.cancelled ? reinstateBtn : cancelBtn).focus();
  }

  function run(cmd, opener) {
    ask(cmd, opener).then(function (answer) {
      if (!answer.ok) return;
      var url = box.querySelector('[data-item-cmd="' + cmd + '"]').dataset.url;
      var payload = { token: box.dataset.token };
      if (answer.ticks.leagues) payload.confirm_leagues = true;
      rcj.command(url, payload, follow).then(function (res) {
        if (!res.ok) return; // rcj.command showed the message; the form keeps its draft
        if (cmd === "delete") { location.assign(res.body.state.next); return; } // the calendar shows the message
        rcj.toast(res.message, { level: "success" });
        if (window.RCJCalendar && window.RCJCalendar.reload) window.RCJCalendar.reload();
      });
    });
  }

  box.addEventListener("click", function (event) {
    var cmd = event.target.closest("[data-item-cmd]");
    if (!cmd) return;
    event.preventDefault();
    run(cmd.dataset.itemCmd, cmd);
  });
})();
