// The Rescue Runs page's generator (templates/rescue/run_overview.html): the time to change a
// field's map is shown only while a field changes its map between rounds, by the mode and the
// picked fields and maps (rescue.schedule_generator.fields_change_maps and
// RescueScheduleGeneratorForm.asks_map_change say the same on the server).
(function () {
  "use strict";
  var block = document.querySelector("[data-map-change]");
  var form = block && block.closest("form");
  if (!form) return;
  function picked(name) {
    return form.querySelectorAll('input[name="' + name + '"]:checked').length;
  }
  function update() {
    var fields = picked("fields_");
    var maps = picked("maps");
    var mode = form.querySelector('input[name="schedule_mode"]:checked');
    var changes = mode && mode.value === "fixedMap"
      ? maps > 1
      : !(fields >= maps && fields % maps === 0);
    block.hidden = !(fields > 0 && maps > 0 && changes);
  }
  form.addEventListener("picklist:change", update);
  form.addEventListener("change", update);
})();
