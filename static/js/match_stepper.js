/**
 * Hooks up +/- buttons on match result entry forms (#27).
 *
 * Expected markup:
 *   <div class="input-group match-stepper">
 *     <button class="js-stepper-dec" data-target="id_home_goals">−</button>
 *     <input id="id_home_goals" class="match-stepper-input" min="0">
 *     <button class="js-stepper-inc" data-target="id_home_goals">+</button>
 *   </div>
 *
 * Works without the script too — the number input is always usable.
 */
(function () {
  function adjust(inputId, delta) {
    var input = document.getElementById(inputId);
    if (!input) return;
    var current = parseInt(input.value, 10);
    if (isNaN(current)) current = 0;
    var next = current + delta;
    if (next < 0) next = 0;
    input.value = next;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function wireStepper(container) {
    container.querySelectorAll(".js-stepper-dec").forEach(function (btn) {
      btn.addEventListener("click", function () {
        adjust(btn.dataset.target, -1);
      });
    });
    container.querySelectorAll(".js-stepper-inc").forEach(function (btn) {
      btn.addEventListener("click", function () {
        adjust(btn.dataset.target, +1);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      wireStepper(document);
    });
  } else {
    wireStepper(document);
  }
})();

/**
 * Toggle the forfeit-side radio group on based on status select.
 *
 * Element: <div class="match-edit-forfeit" data-depends-on="id_status" data-show-when="forfeited">
 *
 * Without JS the block is always visible — acceptable because the
 * form's clean() ignores forfeit_side on non-forfeit submits.
 */
(function () {
  function syncVisibility(container, select) {
    var expected = container.dataset.showWhen;
    container.style.display = select.value === expected ? "" : "none";
  }

  function wireToggle() {
    document.querySelectorAll(".match-edit-forfeit").forEach(function (container) {
      var selectId = container.dataset.dependsOn;
      var select = document.getElementById(selectId);
      if (!select) return;
      syncVisibility(container, select);
      select.addEventListener("change", function () {
        syncVisibility(container, select);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireToggle);
  } else {
    wireToggle();
  }
})();
