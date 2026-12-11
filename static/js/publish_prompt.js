// The publishing question uses the shared confirmation component and existing POST form. The
// page's own block (the question without JavaScript) is hidden once the dialog asks instead.
document.addEventListener("DOMContentLoaded", function () {
  "use strict";
  var prompt = document.getElementById("publish-prompt");
  if (!prompt || !window.rcj || !window.rcj.dialog) return;
  var form = prompt.querySelector("form");
  var yes = form.querySelector('[value="prompt_yes"]');
  var no = form.querySelector('[value="prompt_no"]');
  var asked = window.rcj.dialog.confirm({
    title: prompt.querySelector("h2").textContent,
    body: prompt.querySelector("p").textContent,
    lines: Array.from(prompt.querySelectorAll("li"), function (li) { return li.textContent; }),
    action: yes.textContent,
    cancel: no.textContent,
    modal: true,
    requiredAnswer: true
  });
  prompt.hidden = true;
  asked.then(function (ok) {
    form.requestSubmit(ok ? yes : no);
  });
});
