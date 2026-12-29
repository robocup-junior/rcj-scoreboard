// The calendar item page: Cancel, Reinstate and Delete in its action row (W3-A17). Each asks in
// the one dialog (rcj.dialog) and then sends a command (rcj.command: the four answers). The
// buttons are plain links and a submit button of a small form, so without JavaScript they use
// the old confirmation page and posts.
(function () {
  function init() {
  "use strict";
  var box = document.querySelector("[data-item-box]");
  if (!box || !window.rcj) return;

  var TEXT = {
    cancel: { title: gettext("Cancel this calendar item"), action: gettext("Cancel the calendar item"), anyway: gettext("Cancel the calendar item anyway"), warning: "cancelWarning" },
    reinstate: { title: gettext("Reinstate this calendar item"), action: gettext("Reinstate the calendar item"), anyway: gettext("Reinstate the calendar item anyway"), warning: "reinstateWarning" },
    delete: { title: gettext("Delete this calendar item"), action: gettext("Delete the calendar item"), anyway: gettext("Delete the calendar item anyway"), warning: "deleteWarning", danger: true },
  };
  var cancelBtn = box.querySelector('[data-item-cmd="cancel"]');
  var reinstateBtn = box.querySelector('[data-item-cmd="reinstate"]');

  function ask(cmd, opener) {
    var t = TEXT[cmd];
    var foreign = box.dataset.foreign;
    var ticks = foreign
      ? [{ key: "leagues", required: true, label: t.anyway }]
      : [];
    var body = [box.dataset.lead, box.dataset[t.warning]];
    if (foreign) {
      body.push(interpolate(
        gettext("This calendar item touches %(leagues)s, whose schedule you may not edit."), { leagues: foreign }, true));
    }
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
      publish.textContent = state === "changed" ? gettext("Publish the change") : gettext("Publish");
    }
    var takeBack = box.querySelector("[data-item-take-back]");
    if (takeBack) takeBack.hidden = state === "draft";
  }

  // The state of the item as the server last said it. The answers (ok and stale) go in through
  // store.applyState; the screen follows it in place, so what is typed in the form stays.
  var store = window.rcj.store({ data: { item: { token: box.dataset.token, cancelled: !reinstateBtn.hidden } } });
  var focusAfter = false;
  store.subscribe(function (s) {
    var item = s.data && s.data.item;
    if (!item) return;
    box.dataset.token = item.token;
    var takeBackToken = document.querySelector("#item-take-back [data-item-token]");
    if (takeBackToken) takeBackToken.value = item.token; // Unpublish posts the latest token
    show(cancelBtn, !item.cancelled);
    show(reinstateBtn, item.cancelled);
    var line = document.querySelector("[data-status-line]");
    if (line && s.data.status_html) { line.outerHTML = s.data.status_html; followState(); }
    if (focusAfter) (item.cancelled ? reinstateBtn : cancelBtn).focus();
  });

  function run(cmd, opener) {
    ask(cmd, opener).then(function (answer) {
      if (!answer.ok) return;
      var url = box.querySelector('[data-item-cmd="' + cmd + '"]').dataset.url;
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
    var cmd = event.target.closest("[data-item-cmd]");
    if (!cmd) return;
    event.preventDefault();
    run(cmd.dataset.itemCmd, cmd);
  });
  }
  if (document.readyState === "loading" || !window.rcj) document.addEventListener("DOMContentLoaded", init); else init();
})();
