// The Rescue Runs page's generator (templates/rescue/run_overview.html): the time to change a
// field's map is shown only while fewer fields than maps are picked (rescue.forms.
// RescueScheduleGeneratorForm.asks_map_change says the same on the server).
(function () {
  "use strict";
  var block = document.querySelector("[data-map-change]");
  var form = block && block.closest("form");
  if (!form) return;
  function picked(name) {
    return form.querySelectorAll('input[name="' + name + '"]:checked').length;
  }
  function update() {
    block.hidden = !(picked("fields_") < picked("maps"));
  }
  form.addEventListener("picklist:change", update);
  form.addEventListener("change", update);
})();
