// Calendar item categories: Delete opens the one red dialog on this page instead of a separate
// confirmation page. A category with calendar items asks where they go.
// Without JS the link leads to the confirmation page. The delete itself is a plain
// POST to the same URL as that page, so the server rules (and the audit log) are unchanged.
(function () {
  "use strict";
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("[data-category-delete]");
    if (!link) return;
    event.preventDefault();
    var count = parseInt(link.dataset.count || "0", 10) || 0;
    var others = [];
    try { others = JSON.parse(link.dataset.others || "[]"); } catch (e) { others = []; }
    var items = count + " calendar item" + (count === 1 ? "" : "s");
    var body = count
      ? [items + (count === 1 ? " is" : " are") + " in this category. Move " + (count === 1 ? "it" : "them") + " to another category."]
      : ["No calendar item is in this category."];
    var warning = "The category goes for good. Reminder rules set for it go with it" +
      (count ? "; the moved calendar items follow the rules of the category they move to" : "") + ".";
    rcj.dialog
      .ask({
        title: "Delete the category " + link.dataset.label,
        body: body,
        lines: [warning],
        tone: "red",
        danger: true,
        action: count ? "Move and delete" : "Delete",
        anchor: link,
        select: count ? { label: "Move them to", options: others.map(function (o) { return [String(o[0]), o[1]]; }) } : null,
      })
      .then(function (answer) {
        if (!answer.ok) return;
        var form = rcj.el("form", { method: "post", action: link.getAttribute("href"), hidden: true, "data-swap": "#categories-form" },
          rcj.el("input", { type: "hidden", name: "csrfmiddlewaretoken", value: rcj.csrf() }),
          count && answer.value ? rcj.el("input", { type: "hidden", name: "move_to", value: answer.value }) : null);
        document.body.appendChild(form);
        rcj.form(form);
      });
  });
})();
