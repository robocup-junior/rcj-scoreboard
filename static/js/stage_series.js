// The Stages step of a soccer league (templates/setup/stage_series.html) and the stage form
// (templates/stage/form.html): what follows the stage's type and its knockout size. The boxes of
// each type show through data-reveal-when (page_behaviours.js).
(function () {
  "use strict";

  // The ticked row of the pick list whose field name ends in `name`.
  function pick(scope, name) {
    var box = scope.querySelector('[name$="' + name + '"]:checked');
    return box ? box.value : "";
  }
  // A knockout size "round:N" plays one round, so it has no final and no third-place match.
  function oneRound(size) { return size.indexOf("round:") === 0; }

  // ---- the stage form ------------------------------------------------------------------------
  // The tick is hidden, not disabled, so the stored choice survives a size change.
  var third = document.querySelector("[data-third-place-row]");
  if (third) {
    var help = third.querySelector(".form-text");
    var usual = help && help.textContent;
    var syncTick = function () {
      var size = pick(document, "se_bracket_size");
      third.hidden = oneRound(size);
      // In a page playoff it is the play-off loser's match.
      if (help) help.textContent = size === "page_playoff" ? third.dataset.pagePlayoffHelp : usual;
    };
    document.addEventListener("change", function (e) { if (e.target.name === "se_bracket_size") syncTick(); });
    syncTick();
  }

  // ---- the Stages step -------------------------------------------------------------------------
  var nameDefaults = rcj.data("stage-name-defaults");
  if (!nameDefaults) return;
  var suggestions = Object.values(nameDefaults);

  // The third place tick belongs to a stage that plays a final.
  function syncThird(row) {
    var col = row.querySelector("[data-third-col]");
    if (!col) return;
    var size = pick(row, ".size");
    var shown = pick(row, ".kind") === "knockout" && !oneRound(size);
    var box = col.querySelector("[type=checkbox]");
    if (shown && col.hidden && box && size) box.checked = size !== "2";
    col.hidden = !shown;
    col.querySelectorAll("input").forEach(function (el) { el.disabled = !shown; });
  }
  // A new stage's name follows its type until the host types one (blank or a suggestion).
  function syncName(row) {
    var input = row.querySelector("[data-stage-name-default]");
    var name = nameDefaults[pick(row, ".kind")];
    if (!input || input.dataset.typed || !name) return;
    var value = input.value.trim();
    if (value === "" || suggestions.includes(value)) input.value = name;
  }
  function neighbour(row, step) {
    var rows = Array.from(row.form.querySelectorAll("[data-stage-row]"));
    return rows[rows.indexOf(row) + step];
  }
  // "The top K of each group" is offered only after a group phase; otherwise "the best N". A row
  // switched to "the best N" that way goes back to "the top K" when the group phase returns, unless
  // the host picked an intake in between. The mark is a hidden field, so it survives the page being
  // redrawn by Add stage, Remove or a refused Save.
  function topWas(row) { return row.querySelector('[name$=".group_top_was"]'); }
  function syncIntake(row) {
    var top = row && row.querySelector('[name$=".intake"][value="group_top"]');
    if (!top) return;
    var before = neighbour(row, -1);
    var offered = !!before && pick(before, ".kind") === "group";
    top.disabled = !offered;
    top.closest("[data-pl-row]").classList.toggle("d-none", !offered);
    var best = row.querySelector('[name$=".intake"][value="best_n"]');
    if (!offered && top.checked) {
      best.checked = true;
      best.dispatchEvent(new Event("change", { bubbles: true }));
      // After the event: the row's own listener drops the mark on any intake change.
      topWas(row).value = "1";
    } else if (offered && topWas(row).value && best.checked) {
      top.checked = true;
      top.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (offered) topWas(row).value = "";
  }
  // Until the host touches it, "This is the last round" follows the default: ticked only for a
  // knockout that plays the final.
  function syncLast(row) {
    var box = row.querySelector("[data-last-round] [type=checkbox]");
    if (!box || !box.hasAttribute("data-auto")) return;
    var size = pick(row, ".size");
    box.checked = pick(row, ".kind") === "knockout" && size !== "" && !oneRound(size);
  }

  rcj.onContent(function (part) {
    part.querySelectorAll("[data-stage-row]").forEach(function (row) {
      if (row.dataset.rcjStageReady) return;
      row.dataset.rcjStageReady = "1";
      row.addEventListener("change", function (e) {
        var name = e.target.type === "radio" ? e.target.name : "";
        if (/\.kind$/.test(name)) { syncThird(row); syncName(row); syncIntake(neighbour(row, 1)); syncLast(row); }
        else if (/\.size$/.test(name)) { syncThird(row); syncLast(row); }
        else if (/\.last$/.test(e.target.name)) e.target.removeAttribute("data-auto");
        else if (/\.intake$/.test(name) && topWas(row)) topWas(row).value = "";
      });
      var nameInput = row.querySelector("[data-stage-name-default]");
      if (nameInput) nameInput.addEventListener("input", function () { nameInput.dataset.typed = "1"; });
    });
    part.querySelectorAll("[data-stage-row]").forEach(function (row) { syncThird(row); syncIntake(row); });
  });

  // After "Add stage" the page is shown again: land on the new row instead of the top.
  var target = document.getElementById(rcj.data("stage-focus"));
  if (target) {
    target.scrollIntoView({ block: "center" });
    target.focus({ preventScroll: true });
  }
})();
