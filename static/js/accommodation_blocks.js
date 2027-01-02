// Accommodation, Blocks tab (people/accommodation_blocks.html). Says, night by night as the form
// stands, the beds of the total that no block holds: the total less the beds of the top-level
// blocks, where there are more. An empty night box shows the number per night it keeps, and a
// box with a number of its own is tinted.
(function () {
  "use strict";
  var data = document.getElementById("accommodation-night-labels");
  var form = document.querySelector("[data-blocks-form]");
  var said = document.getElementById("accommodation-unblocked");
  if (!data || !form || !said) return;
  var labels = JSON.parse(data.textContent);
  var nights = Object.keys(labels).sort();

  function field(name) {
    return form.querySelector("[name='" + name + "']");
  }

  function number(input) {
    var n = input ? parseInt(input.value, 10) : NaN;
    return isNaN(n) ? null : n;
  }

  // The beds of each night: its own number while "Nights differ" is ticked, else the one per night.
  function beds(prefix, name) {
    var usual = number(field(prefix + name));
    var differ = field(prefix + "nights_differ");
    var out = {};
    nights.forEach(function (night) {
      var box = field(prefix + "night_" + night);
      var own = differ && differ.checked ? number(box) : null;
      if (box) {
        box.placeholder = usual === null ? "" : String(usual);
        box.classList.toggle("own", own !== null);
      }
      out[night] = own === null ? usual : own;
    });
    return out;
  }

  function and(words) {
    if (words.length < 2) return words.join("");
    var parts = { words: words.slice(0, -1).join(", "), last: words[words.length - 1] };
    return interpolate(gettext("%(words)s and %(last)s"), parts, true);
  }

  function check() {
    var total = beds("", "accommodation_total_beds");
    var held = {};
    nights.forEach(function (night) {
      held[night] = 0;
    });
    form.querySelectorAll("[data-block-row]").forEach(function (row) {
      var prefix = row.getAttribute("data-prefix") + "-";
      var own = beds(prefix, "beds");
      var name = field(prefix + "name");
      var gone = field(prefix + "DELETE");
      var parent = field(prefix + "parent");
      if (!name || !name.value.trim() || (gone && gone.checked) || (parent && parent.value)) return;
      nights.forEach(function (night) {
        held[night] += own[night] || 0;
      });
    });
    var lines = [];
    nights.forEach(function (night) {
      var left = total[night] === null ? 0 : total[night] - held[night];
      if (left > 0) {
        lines.push(interpolate(gettext("%(beds)s on %(night)s"), { beds: left, night: labels[night] }, true));
      }
    });
    said.hidden = !lines.length;
    said.textContent = lines.length
      ? interpolate(
        gettext("Beds in no block: %(beds)s. Give them to a block, or lower the total."),
        { beds: and(lines) },
        true
      )
      : "";
  }

  form.addEventListener("input", check);
  form.addEventListener("change", check);
  check();
})();
