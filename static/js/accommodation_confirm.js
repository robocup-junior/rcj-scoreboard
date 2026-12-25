// Asks the LOC before a bed goes over the beds (people/accommodation_confirm.html). The page ships
// what each block and night would go over (core.people.accommodation_beds.Ledger.over_by_level);
// this file joins the lines of the picked ones and marks the Save button for page_behaviours.js,
// which asks with the shared dialog; the hidden override carries the yes, compared as text.
// Without JS (or when the counts moved meanwhile) the server asks on the page itself.
(function () {
  "use strict";
  var map = rcj.data("accommodation-beds-data");
  var form = document.getElementById("accommodation-decision-form");
  if (!map || !form) return;
  var save = form.querySelector("[data-accommodation-save]");
  var override = form.querySelector("input[name=override]");

  function values(selector) {
    return Array.prototype.map.call(form.querySelectorAll(selector), function (box) { return box.value; });
  }

  function over() {
    var decision = values("input[name=decision]:checked")[0];
    if (!decision || decision === "rework") return [];
    var pick = decision === "approve" ? map.asIs : {
      block: values("input[name=block]:checked")[0] || "",
      nights: values("input[name=nights]:checked").sort()
    };
    var lines = [];
    map.over[pick.block].forEach(function (level) {
      pick.nights.forEach(function (night) { if (level[night]) lines.push(level[night]); });
    });
    return lines;
  }

  function mark() {
    var lines = over();
    override.value = lines.join("; ");
    if (lines.length) {
      save.setAttribute("data-confirm-button", map.question + " " + lines.join("; ") + ".");
      save.setAttribute("data-confirm-label", "Confirm anyway");
    } else {
      save.removeAttribute("data-confirm-button");
      save.removeAttribute("data-confirm-label");
    }
  }

  form.addEventListener("change", mark);
  form.addEventListener("input", mark);
  mark();
})();
