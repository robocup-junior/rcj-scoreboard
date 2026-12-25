// The dashboard's to-do filter (templates/tournament/_todo_filter_controls.html): ticking
// "No league" turns "Show tournament-wide to-dos" on, and turning the switch off unticks "No
// league". It runs in the capture phase, before the pick list and page_behaviours.js submit the form,
// so the request carries both. The server applies the first rule too (core.setup.todo_panel).
(function () {
  "use strict";
  if (window.RCJTodoFilter) return; // tab_swap.js runs the swapped region's scripts again
  window.RCJTodoFilter = true;
  document.addEventListener("change", function (e) {
    var box = e.target;
    var form = box.form;
    if (!form) return;
    if (box.matches('input[name="league"][value="none"]') && box.checked) {
      var wide = form.querySelector('input[name="wide"][type="checkbox"]');
      if (wide) wide.checked = true;
    } else if (box.matches('input[name="wide"][type="checkbox"]') && !box.checked) {
      var none = form.querySelector('input[name="league"][value="none"]');
      if (!none || !none.checked) return;
      none.checked = false;
      var list = none.closest("[data-picklist]");
      if (list && list.picklist) list.picklist.refresh();
    }
  }, true);
})();
