// The accommodation form (templates/people/accommodation_form.html): the travel and room cards show
// only while the volunteer needs a bed, the proof only for a flight or a train, and the travel times
// only for a car. The server checks the same (core.forms.accommodation).
(function () {
  "use strict";

  var form = document.querySelector("[data-accommodation-form]");
  if (!form) return;
  var rest = form.querySelector("[data-needs-bed]");
  var leaving = form.querySelector("[data-not-coming]");

  function render() {
    var picked = form.querySelector('input[name="answer"]:checked');
    rest.hidden = !picked || picked.value !== "needed";
    leaving.hidden = !picked || picked.value !== "not_coming";
    var travel = form.querySelector('input[name="travel_mode"]:checked');
    form.querySelectorAll("[data-for-travel]").forEach(function (part) {
      var modes = part.getAttribute("data-for-travel").split(" ");
      part.hidden = !travel || modes.indexOf(travel.value) < 0;
    });
  }

  form.addEventListener("change", render);
  render();
})();
