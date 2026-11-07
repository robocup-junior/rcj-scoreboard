// Setup options on the tournament form (templates/tournament/_settings_fields.html): each
// option shows "default" or "changed" beside it, the foot line counts what differs, and
// "Reset all setup options to their defaults" puts every option and role back at once, with
// a toast and no confirmation (SW3-1 variant 1; WZ-06). Without this script the form posts as
// before and the markers show the saved state.
(function () {
  "use strict";

  function toast(message) {
    if (window.rcj && window.rcj.toast) window.rcj.toast(message, { level: "success" });
    else if (window.rcjToast) window.rcjToast(message, { level: "success" });
  }

  function init(root) {
    if (root.dataset.ready) return;
    root.dataset.ready = "1";
    var foot = root.querySelector("[data-opt-foot]");
    var resetButton = root.querySelector("[data-opt-reset]");

    // Every checkbox that has a default: a plain option (its row says the default) or a role of
    // the roles list (``data-opt-default`` on the box itself).
    function boxes() {
      var out = [];
      root.querySelectorAll("[data-opt]").forEach(function (row) {
        var box = row.querySelector('input[type="checkbox"]');
        if (box) out.push({ box: box, def: row.dataset.optDefault === "1", row: row });
      });
      root.querySelectorAll('input[type="checkbox"][data-opt-default]').forEach(function (box) {
        out.push({ box: box, def: box.dataset.optDefault === "1", row: box.closest("[data-pl-row]") });
      });
      return out;
    }

    function mark(item) {
      var changed = item.box.checked !== item.def;
      var text = changed ? "changed, default: " + (item.def ? "on" : "off") : "default: " + (item.def ? "on" : "off");
      if (item.row && item.row.hasAttribute("data-opt")) {
        var chip = item.row.querySelector("[data-opt-chip]");
        chip.dataset.state = changed ? "changed" : "default";
        chip.textContent = text;
      } else if (item.row) {
        // A role: a marker drawn by CSS, so the pick list's search never reads it as text.
        item.row.dataset.chip = changed ? "changed" : "default";
      }
      return changed;
    }

    function refresh() {
      var items = boxes();
      var changed = 0;
      var rolesChanged = 0;
      items.forEach(function (item) {
        if (mark(item)) {
          changed += 1;
          if (!item.row || !item.row.hasAttribute("data-opt")) rolesChanged += 1;
        }
      });
      var group = root.querySelector("[data-opt-group] [data-opt-chip]");
      if (group) {
        group.dataset.state = rolesChanged ? "changed" : "default";
        group.textContent = rolesChanged
          ? "changed: " + rolesChanged + (rolesChanged === 1 ? " role differs" : " roles differ") + " (default: all ticked, Host never)"
          : "default: all ticked, Host never";
      }
      if (foot) {
        foot.textContent = changed
          ? changed + (changed === 1 ? " setting differs" : " settings differ") + " from the defaults."
          : "Everything is at its default.";
      }
    }

    root.addEventListener("change", refresh);
    if (resetButton) {
      resetButton.addEventListener("click", function () {
        boxes().forEach(function (item) {
          if (item.box.checked !== item.def) {
            item.box.checked = item.def;
            // The pick list counts and the markers follow a change event.
            item.box.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
        refresh();
        toast("All setup options are back to their defaults");
      });
    }
    refresh();
  }

  function boot() {
    document.querySelectorAll("[data-setup-options]").forEach(init);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
