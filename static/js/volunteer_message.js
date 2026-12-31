// Email volunteers (templates/people/message.html): select a whole group, fill in a template, and
// save the email as a template.
(function () {
  "use strict";
  var form = document.getElementById("volunteer-message");
  if (!form) return;
  var byId = function (id) { return document.getElementById(id); };
  var texts = JSON.parse(byId("message-templates").textContent);
  var subject = form.querySelector('[name="subject"]'), body = form.querySelector('[name="html_body"]');
  var first = form.querySelector('input[name="to"]');
  var people = first && first.closest("[data-picklist]");

  form.addEventListener("click", function (e) {
    var button = e.target.closest("[data-pick-ids]");
    if (button && people) people.picklist.set(button.getAttribute("data-pick-ids").split(","));
  });

  var picker = byId("message-template");
  if (picker) picker.addEventListener("change", function (e) {
    var text = e.target.type === "radio" && texts[e.target.value];
    if (!text) return;
    subject.value = text.subject;
    body.value = text.html_body;
    if (body._quill) body._quill.clipboard.dangerouslyPasteHTML(text.html_body);
  });

  var save = byId("new-template-save");
  if (save) save.addEventListener("click", function () {
    var topic = form.querySelector('input[name="new_template_topic"]:checked');
    var status = byId("new-template-status");
    fetch(form.dataset.saveUrl, {
      method: "POST",
      headers: { "X-CSRFToken": form.querySelector('[name="csrfmiddlewaretoken"]').value, "Accept": "application/json" },
      body: new URLSearchParams({
        name: byId("new-template-name").value, topic: topic ? topic.value : "",
        subject: subject.value, html_body: body.value,
      }),
      credentials: "same-origin",
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, json: j }; }); }).then(function (res) {
      status.textContent = res.ok ? 'Saved as "' + res.json.name + '". It is under Templates.' : (res.json.error || "The template was not saved.");
    }).catch(function () { status.textContent = "The template was not saved. Check your connection and try again."; });
  });
})();
