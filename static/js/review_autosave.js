// Saves a review draft as the reviewer clicks a score (documents.review.ReviewFormView,
// action=autosave). Submitting stays a normal form post; a submitted review is never saved here.
(function () {
  "use strict";
  // The "Hide range descriptions" switch is remembered in this browser (CSS does the hiding).
  var hide = document.querySelector("[data-hide-legend]");
  if (hide) {
    try {
      hide.checked = localStorage.getItem("review-hide-legend") === "1";
      hide.addEventListener("change", function () {
        localStorage.setItem("review-hide-legend", hide.checked ? "1" : "0");
      });
    } catch (e) {
      /* storage blocked: the switch still works for this page */
    }
  }
  var form = document.querySelector("form[data-review-autosave]");
  if (!form) return;
  var status = form.querySelector("[data-autosave-status]");
  var pending = null;
  var queued = false;

  function say(text, bad) {
    if (!status) return;
    status.textContent = text;
    status.classList.toggle("text-danger", !!bad);
  }

  function save() {
    if (pending) {
      queued = true;
      return;
    }
    var data = new FormData(form);
    data.set("action", "autosave");
    say("Saving…");
    pending = fetch(window.location.href, {
      method: "POST",
      body: data,
      credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    })
      .then(function (response) {
        return response.json().then(function (body) {
          if (response.ok) {
            say("Saved.");
          } else {
            say(body.error || "Not saved: check the marked scores.", true);
          }
        });
      })
      .catch(function () {
        say("Not saved: no connection. Your clicks are kept on the page.", true);
      })
      .then(function () {
        pending = null;
        if (queued) {
          queued = false;
          save();
        }
      });
  }

  form.addEventListener("change", function (e) {
    if (e.target.matches("input[type=radio]")) save();
  });

  // The reset button beside each score bar clears that question's score (saved empty).
  form.addEventListener("click", function (e) {
    var reset = e.target.closest("[data-score-reset]");
    if (!reset) return;
    var bar = reset.closest(".score-bar");
    var picked = bar && bar.querySelector("input[type=radio]:checked");
    if (!picked) return;
    picked.checked = false;
    save();
  });
})();
