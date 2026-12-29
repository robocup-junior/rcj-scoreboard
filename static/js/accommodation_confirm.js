// Asks the LOC before a bed goes over the beds (people/accommodation_confirm.html). Counts as
// core.people.accommodation.Ledger.over does, from the map the page ships, and marks the Save
// button for confirm_forms.js, which asks with the shared dialog; the hidden override carries
// the yes. Without JS (or when the counts moved meanwhile) the server asks on the page itself.
(function () {
  "use strict";
  var data = document.getElementById("accommodation-beds-data");
  var form = document.getElementById("accommodation-decision-form");
  if (!data || !form) return;
  var map = JSON.parse(data.textContent);
  var save = form.querySelector("[data-accommodation-save]");
  var override = form.querySelector("input[name=override]");
  var heldIn = map.held.blocks.map(String);

  function chain(pk) {
    var out = [];
    while (pk !== null && pk !== undefined && map.blocks[pk]) {
      out.push(String(pk));
      pk = map.blocks[pk].parent;
    }
    return out;
  }

  function line(name, night, taken, beds) {
    if (beds === null || beds === undefined || taken + 1 <= beds) return [];
    var excess = taken + 1 - beds;
    // The words of core.people.accommodation._over_line, which the server compares.
    var text = ngettext(
      "%(name)s, %(night)s: %(excess)s bed over (%(taken)s of %(beds)s)",
      "%(name)s, %(night)s: %(excess)s beds over (%(taken)s of %(beds)s)",
      excess
    );
    var values = { name: name, night: map.labels[night], excess: excess, taken: taken + 1, beds: beds };
    return [interpolate(text, values, true)];
  }

  function picked() {
    var decision = form.querySelector("input[name=decision]:checked");
    if (!decision || decision.value === "rework") return null;
    if (decision.value === "approve") return map.asIs;
    var block = form.querySelector("input[name=block]:checked");
    var nights = Array.prototype.map.call(form.querySelectorAll("input[name=nights]:checked"), function (box) {
      return box.value;
    });
    return { block: block ? block.value : null, nights: nights.sort() };
  }

  function over() {
    var pick = picked();
    if (!pick) return [];
    var lines = [];
    chain(pick.block).forEach(function (pk) {
      pick.nights.forEach(function (night) {
        if (heldIn.indexOf(pk) >= 0 && map.held.nights.indexOf(night) >= 0) return;
        lines = lines.concat(line(map.blocks[pk].name, night, map.taken[pk + " " + night] || 0, map.blocks[pk].beds[night]));
      });
    });
    pick.nights.forEach(function (night) {
      if (map.held.nights.indexOf(night) < 0) {
        lines = lines.concat(line(gettext("Total"), night, map.total[night] || 0, map.totalBeds[night]));
      }
    });
    return lines;
  }

  function mark() {
    var lines = over();
    override.value = lines.join("; ");
    if (lines.length) {
      save.setAttribute("data-confirm-button", map.question + " " + lines.join("; ") + ".");
      save.setAttribute("data-confirm-label", gettext("Confirm anyway"));
    } else {
      save.removeAttribute("data-confirm-button");
      save.removeAttribute("data-confirm-label");
    }
  }

  form.addEventListener("change", mark);
  form.addEventListener("input", mark);
  mark();
})();
