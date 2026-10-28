(function () {
  "use strict";
  document.querySelectorAll("[data-judge-completion]").forEach((completion) => {
    const form = completion.closest("form");
    const save = form.querySelector("[data-save-score]");
    const sign = form.querySelector("[data-sign-result]");
    const checks = Array.from(completion.querySelectorAll('input[type="checkbox"]'));
    function update() {
      const confirmed = checks.length === 2 && checks.every((input) => input.checked);
      sign.disabled = !confirmed;
      save.classList.toggle("btn-primary", !confirmed);
      sign.classList.toggle("btn-primary", confirmed);
      completion.querySelector("[data-sign-help]").textContent = confirmed ? "Both confirmations are checked. Signing locks this result in the judge screen." : "Check both confirmations to sign. You can still save a score for review.";
    }
    checks.forEach((input) => input.addEventListener("change", update)); update();
  });
  document.querySelectorAll("[data-tiles-body]").forEach((body) => {
    if (body.children.length) return;
    const row = body.insertRow(); const cell = row.insertCell();
    cell.colSpan = body.closest("table").querySelectorAll("th").length;
    cell.textContent = "This map has no scoring tiles. Check the course with the host before recording a result.";
  });
})();
