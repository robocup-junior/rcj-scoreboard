// The Rescue Runs page's generator (templates/rescue/run_overview.html): the time to change a
// field's map is shown only while a field changes its map between rounds: not with as many
// fields as maps, or a multiple of them (rescue.schedule_generator.fields_change_maps and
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
    block.hidden = !(fields > 0 && maps > 0 && !(fields >= maps && fields % maps === 0));
  }
  form.addEventListener("picklist:change", update);
  form.addEventListener("change", update);
})();
