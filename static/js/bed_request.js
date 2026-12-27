// The bed request on the volunteer application (people/_bed_request.html). The team question shows
// while "travelling with a team" is ticked, and staying with the team closes the request. The
// nights show while a bed is asked for; one between two days the volunteer helps is ticked with
// them, until it is ticked or unticked by hand. Without JS every field shows and the server
// decides (core.forms.join).
(function () {
  "use strict";

  var ask = document.querySelector("[data-team-ask]");
  if (!ask) return;
  var team = document.querySelector('[name="travelling_with_team"]');
  var staying = Array.prototype.slice.call(ask.querySelectorAll('[type="radio"]'));
  var request = document.querySelector("[data-bed-request]");

  function staysWithTeam() {
    return staying.some(function (radio) {
      return radio.checked && radio.value === "yes";
    });
  }

  function renderTeam() {
    ask.hidden = !team.checked;
    if (!team.checked) staying.forEach(function (radio) { radio.checked = false; });
    if (!request) return;
    var closed = staysWithTeam();
    request.disabled = request.hidden = closed;
    ask.querySelector("[data-team-closed]").hidden = !closed;
  }

  [team].concat(staying).forEach(function (input) {
    input.addEventListener("change", renderTeam);
  });
  renderTeam();
  if (!request) return;

  var bed = request.querySelector('[name="wants_bed"]');
  var details = request.querySelector("[data-bed-details]");
  var picker = request.querySelector("[data-nights-picker]");
  var days = Array.prototype.slice.call(picker.querySelectorAll("[data-bed-day]"));
  var nights = Array.prototype.slice.call(picker.querySelectorAll('[name="nights"]'));
  var ticks = {};
  document.querySelectorAll('[name="available_days"]').forEach(function (tick) {
    ticks[tick.value] = tick;
  });

  function helps(day) {
    var tick = ticks[day.getAttribute("data-bed-day")];
    return Boolean(tick && tick.checked);
  }

  // A night's bar stands between the day it starts on and the next morning.
  function between(night) {
    var bar = night.closest(".nights-bar");
    return helps(bar.previousElementSibling) && helps(bar.nextElementSibling);
  }

  var byHand = nights.map(function (night) {
    return bed.checked && night.checked !== between(night);
  });

  function render() {
    details.hidden = !bed.checked;
    days.forEach(function (day) { day.classList.toggle("off", !helps(day)); });
    nights.forEach(function (night, i) {
      if (!byHand[i]) night.checked = between(night);
    });
    picker.dispatchEvent(new Event("change"));
  }

  nights.forEach(function (night, i) {
    night.addEventListener("change", function () { byHand[i] = true; });
  });
  bed.addEventListener("change", render);
  Object.keys(ticks).forEach(function (day) { ticks[day].addEventListener("change", render); });
  render();
})();
