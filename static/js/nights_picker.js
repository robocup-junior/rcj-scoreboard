// The nights picker (people/_nights_picker.html). Says the ticked nights below the days as stays,
// each from its first evening to its last morning, as core.people.accommodation.night_words
// does; marks an unticked night between two ticked ones "no bed"; and, while a confirmed bed is
// changed (data-final), marks each night "new" or "dropped". data-no-gap leaves out "no bed". Without JS the ticks still work.
(function () {
  "use strict";

  // "3 nights: Thu 8 – Sat 10 and Sun 11 – Mon 12."
  function sentence(n, stays) {
    return interpolate(
      ngettext("%(count)s night: %(stays)s.", "%(count)s nights: %(stays)s.", n),
      { count: n, stays: stays },
      true
    );
  }

  function and(words) {
    if (words.length < 2) return words.join("");
    return interpolate(gettext("%(list)s and %(last)s"), {
      list: words.slice(0, -1).join(", "),
      last: words[words.length - 1],
    }, true);
  }

  function keys(picker, name) {
    var value = picker.getAttribute(name);
    return value === null ? null : value.split(" ").filter(Boolean);
  }

  function setUp(picker) {
    var bars = Array.prototype.slice.call(picker.querySelectorAll(".nights-bar"));
    var said = picker.querySelector(".nights-said");
    var lead = picker.getAttribute("data-lead");
    var asked = keys(picker, "data-asked") || [];
    var final = keys(picker, "data-final");
    var noGap = picker.hasAttribute("data-no-gap");
    // Each bar stands between the day its night starts on and the next morning. Two nights that
    // follow each other share the day between them.
    var nights = bars.map(function (bar) {
      return bar.querySelector("input").value;
    });

    function words(picked) {
      var stays = [];
      nights.forEach(function (night, i) {
        if (picked.indexOf(night) < 0) return;
        var evening = bars[i].previousElementSibling;
        var morning = bars[i].nextElementSibling;
        var last = stays[stays.length - 1];
        if (last && last[1] === evening) last[1] = morning;
        else stays.push([evening, morning]);
      });
      return and(stays.map(function (stay) {
        return stay[0].getAttribute("data-short") + " – " + stay[1].getAttribute("data-short");
      }));
    }

    function render() {
      var ticked = nights.filter(function (night, i) {
        return bars[i].querySelector("input").checked;
      });
      var first = nights.indexOf(ticked[0]);
      var last = nights.indexOf(ticked[ticked.length - 1]);
      bars.forEach(function (bar, i) {
        var on = bar.querySelector("input").checked;
        var kind = "";
        if (final && on !== (final.indexOf(nights[i]) >= 0)) kind = on ? "new" : "dropped";
        else if (!noGap && !on && i > first && i < last) kind = "gap";
        bar.classList.toggle("new", kind === "new");
        bar.classList.toggle("dropped", kind === "dropped");
        bar.classList.toggle("gap", kind === "gap");
        bar.querySelector(".nights-mark").textContent =
          kind === "gap" ? gettext("no bed") : { new: gettext("new"), dropped: gettext("dropped") }[kind] || bar.getAttribute("data-mark");
      });
      var text = ticked.length
        ? (lead ? lead + " " : "") + sentence(ticked.length, words(ticked))
        : gettext("No night ticked.");
      // Only the organizers' page passes data-lead, data-final and data-asked.
      if (final) {
        text += " " + (final.length
          ? interpolate(gettext("Confirmed now: %(nights)s"), { nights: sentence(final.length, words(final)) }, true)
          : gettext("Confirmed now: none."));
      } else if (asked.length) {
        text += " " + interpolate(gettext("Asked for %(count)s: %(nights)s."), { count: asked.length, nights: words(asked) }, true);
      }
      said.textContent = text;
    }

    picker.addEventListener("change", render);
    render();
  }

  document.querySelectorAll("[data-nights-picker]").forEach(setUp);
})();
