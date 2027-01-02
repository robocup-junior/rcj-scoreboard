// Calendar item categories: Delete opens the one red dialog on this page instead of a separate
// confirmation page (CA-09, dialog part). A category with calendar items asks where they go.
// Without JS the link still leads to the old confirmation page. The delete itself is a plain
// POST to the same URL as that page, so the server rules (and the audit log) are unchanged.
(function () {
  "use strict";
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("[data-category-delete]");
    if (!link || !window.rcj || !window.rcj.dialog) return;
    event.preventDefault();
    var count = parseInt(link.dataset.count || "0", 10) || 0;
    var others = [];
    try { others = JSON.parse(link.dataset.others || "[]"); } catch (e) { others = []; }
    var body = count
      ? [interpolate(ngettext(
          "%(n)s calendar item is in this category. Move it to another category.",
          "%(n)s calendar items are in this category. Move them to another category.",
          count
        ), { n: count }, true)]
      : [gettext("No calendar item is in this category.")];
    var warning = count
      ? gettext("The category goes for good. Reminder rules set for it go with it; the moved calendar items follow the rules of the category they move to.")
      : gettext("The category goes for good. Reminder rules set for it go with it.");
    window.rcj.dialog
      .ask({
        title: interpolate(gettext("Delete the category %(name)s"), { name: link.dataset.label }, true),
        body: body,
        lines: [warning],
        tone: "red",
        danger: true,
        action: count ? gettext("Move and delete") : gettext("Delete"),
        anchor: link,
        select: count ? { label: gettext("Move them to"), options: others.map(function (o) { return [String(o[0]), o[1]]; }) } : null,
      })
      .then(function (answer) {
        if (!answer.ok) return;
        var form = document.createElement("form");
        form.method = "post";
        form.action = link.getAttribute("href");
        form.hidden = true;
        function field(name, value) {
          var input = document.createElement("input");
          input.type = "hidden";
          input.name = name;
          input.value = value;
          form.appendChild(input);
        }
        field("csrfmiddlewaretoken", window.rcj.csrf());
        if (count && answer.value) field("move_to", answer.value);
        document.body.appendChild(form);
        form.dataset.swap = "#categories-form";
        window.rcj.form(form);
      });
  });
})();
