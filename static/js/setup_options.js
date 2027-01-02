// Setup options on the tournament form (templates/tournament/_settings_fields.html): each
// option shows "default" or "changed" beside it (WZ-06). Without this script the form posts as
// before and the markers show the saved state.
(function () {
  "use strict";

  function init(root) {
    if (root.dataset.ready) return;
    root.dataset.ready = "1";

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
      if (item.row && item.row.hasAttribute("data-opt")) {
        var chip = item.row.querySelector("[data-opt-chip]");
        chip.dataset.state = changed ? "changed" : "default";
        chip.textContent = changed
          ? (item.def ? gettext("changed, default: on") : gettext("changed, default: off"))
          : (item.def ? gettext("default: on") : gettext("default: off"));
      } else if (item.row) {
        // A role: a marker drawn by CSS, so the pick list's search never reads it as text.
        // ``data-chip`` is the state, ``data-chip-text`` the word shown.
        item.row.dataset.chip = changed ? "changed" : "default";
        item.row.dataset.chipText = changed ? gettext("changed") : gettext("default");
      }
      return changed;
    }

    function refresh() {
      var items = boxes();
      var rolesChanged = 0;
      items.forEach(function (item) {
        if (mark(item) && (!item.row || !item.row.hasAttribute("data-opt"))) rolesChanged += 1;
      });
      var group = root.querySelector("[data-opt-group] [data-opt-chip]");
      if (group) {
        group.dataset.state = rolesChanged ? "changed" : "default";
        group.textContent = rolesChanged
          ? interpolate(ngettext(
            "changed: %(n)s role differs (default: all ticked, Host never)",
            "changed: %(n)s roles differ (default: all ticked, Host never)",
            rolesChanged), { n: rolesChanged }, true)
          : gettext("default: all ticked, Host never");
      }
    }

    root.addEventListener("change", refresh);
    refresh();
  }

  function boot() {
    document.querySelectorAll("[data-setup-options]").forEach(init);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
