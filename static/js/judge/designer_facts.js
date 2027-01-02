/* The judge screen designer, library mode: the template's facts (name, league, year, variant, notes)
 * in the header card. They are part of the draft (`api.facts()`), saved with the layout and undone
 * with it. `D.Facts.mount(el, api)` returns `{render()}`; the card is built once and render() only
 * updates the fields the organizer is not typing in. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var esc = window.RCJJudge.util.esc;

  function mount(el, api) {
    var f = api.facts();
    el.innerHTML = field("Name", "jd-f-name", '<input class="form-control" id="jd-f-name" data-k="name" maxlength="120">')
      + field("League", "jd-f-league", '<select class="form-select" id="jd-f-league" data-k="league_type">' + f.league_choices.map(function (c) {
        return '<option value="' + esc(c[0]) + '">' + esc(c[1]) + "</option>";
      }).join("") + "</select>", "A stage's screen is copied from the template with its rule set's league, year and variant.")
      + field("Year", "jd-f-year", '<input class="form-control" id="jd-f-year" data-k="year" type="number" inputmode="numeric" min="2000" max="2100">')
      + field("Variant", "jd-f-variant", '<input class="form-control" id="jd-f-variant" data-k="variant" maxlength="20">', "Leave empty for the main competition; Line Entry is “entry”.")
      + field("Notes", "jd-f-notes", '<textarea class="form-control" id="jd-f-notes" data-k="notes" rows="2"></textarea>');
    el.classList.add("jd-facts-grid");

    function field(label, id, control, help) {
      return '<div class="mb-3"><label class="form-label" for="' + id + '">' + label + "</label>" + control + (help ? '<div class="form-text">' + help + "</div>" : "") + "</div>";
    }

    function render() {
      var facts = api.facts();
      el.querySelectorAll("[data-k]").forEach(function (n) {
        var v = facts[n.dataset.k] == null ? "" : String(facts[n.dataset.k]);
        if (document.activeElement !== n && n.value !== v) n.value = v;
      });
    }

    function onInput(e) {
      var n = e.target.closest("[data-k]");
      if (!n || api.readonly()) return;
      var k = n.dataset.k, v = n.type === "number" ? (n.value === "" ? "" : parseInt(n.value, 10)) : n.value;
      api.commit("Change the template's " + (k === "league_type" ? "league" : k), function () { api.facts()[k] = v; }, "fact:" + k);
    }

    el.addEventListener("input", onInput);
    el.addEventListener("change", onInput);
    render();
    return { render: render };
  }

  D.Facts = { mount: mount };
})();
