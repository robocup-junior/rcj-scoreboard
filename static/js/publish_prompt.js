// The publishing question uses the shared confirmation component and existing POST form.
document.addEventListener("DOMContentLoaded", function () {
  "use strict";
  var prompt = document.getElementById("publish-prompt");
  if (!prompt || !window.rcj || !window.rcj.dialog) return;
  var form = prompt.querySelector("form");
  var yes = form.querySelector('[value="prompt_yes"]');
  var no = form.querySelector('[value="prompt_no"]');
  window.rcj.dialog.confirm({
    title: prompt.querySelector("h2").textContent,
    body: prompt.querySelector("p").textContent,
    lines: Array.from(prompt.querySelectorAll("li"), function (li) { return li.textContent; }),
    action: yes.textContent,
    cancel: no.textContent,
    modal: true,
    requiredAnswer: true
  }).then(function (ok) {
    form.requestSubmit(ok ? yes : no);
  });
});
