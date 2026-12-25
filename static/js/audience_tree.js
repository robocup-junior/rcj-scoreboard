// The audience tree (core.forms.audience.AudienceTree): the pick list in value mode plus
//  * Members / Mentors on each "<Discipline> teams" heading (the hidden <name>__contacts inputs
//    carry the choice; they are active only while something under that discipline's teams is
//    ticked),
//  * one checkbox per person: ticking a referee or volunteer under one league ticks them under
//    every league (and in the people list),
//  * the live list "This will notify: ..." from the preview URL, and "already included" on the
//    people the ticked groups already reach.
(function () {
  "use strict";

  function setup(root) {
    if (root.audienceTree) return;
    root.audienceTree = true;
    var name = root.getAttribute("data-name");
    var main = root.querySelector("[data-aud-main]");
    var previewUrl = root.getAttribute("data-preview-url");
    var live = root.querySelector("[data-aud-live-text]");
    var contacts = Array.prototype.slice.call(root.querySelectorAll("input[data-aud-contact]"));

    function ticked(value) {
      var box = main.querySelector('input[type="checkbox"][name="' + name + '"][value="' + value + '"]');
      return !!(box && box.checked);
    }
    function sectionActive(hidden) {
      var disc = hidden.getAttribute("data-for").split(":")[2];
      if (ticked("everyone") || ticked("d:" + disc) || ticked("s:teams:" + disc)) return true;
      var head = main.querySelector('input[type="checkbox"][value="s:teams:' + disc + '"]');
      var group = head && head.closest("[data-pl-group]");
      if (!group) return false;
      return !!group.querySelector('[data-pl-row] input[type="checkbox"]:checked, [data-pl-head] input[type="checkbox"]:checked:not([value="s:teams:' + disc + '"])');
    }

    // Members / Mentors on the section heading.
    var wraps = {}, pairs = [];
    contacts.forEach(function (hidden) {
      var forValue = hidden.getAttribute("data-for");
      var tick = main.querySelector('input[type="checkbox"][value="' + forValue + '"]');
      var head = tick && tick.closest("[data-pl-head]");
      if (!head) return;
      var wrap = wraps[forValue];
      if (!wrap) {
        wrap = rcj.el("span", { class: "aud-contacts" }, "for:");
        head.insertBefore(wrap, head.querySelector("[data-pl-n]"));
        wrap.hidden0 = [];
        wraps[forValue] = wrap;
      }
      var kind = hidden.getAttribute("data-label");
      var box = rcj.el("input", {
        type: "checkbox", class: "form-check-input", checked: !hidden.disabled, "aria-label": kind + " of " + forValue,
        onchange: function () { hidden.disabled = !box.checked; refresh(); },
      });
      wrap.appendChild(rcj.el("label", null, box, " " + kind));
      wrap.hidden0.push(hidden);
      pairs.push([box, hidden]);
    });

    function updateContacts() {
      Object.keys(wraps).forEach(function (key) {
        var wrap = wraps[key];
        var inactive = !sectionActive(wrap.hidden0[0]);
        if (inactive) wrap.setAttribute("data-inactive", ""); else wrap.removeAttribute("data-inactive");
        wrap.querySelectorAll("input").forEach(function (b) { b.disabled = inactive; });
      });
    }

    // One person, one value: the same value is ticked everywhere it is listed.
    function sync(box) {
      if (!/^[rvu]:/.test(box.value)) return;
      root.querySelectorAll('input[type="checkbox"][name="' + name + '"]').forEach(function (other) {
        if (other !== box && other.value === box.value) other.checked = box.checked;
      });
      root.querySelectorAll("[data-picklist]").forEach(function (list) {
        if (list.picklist) list.picklist.refresh();
      });
    }

    function values() {
      var out = [];
      root.querySelectorAll('input[type="checkbox"][name="' + name + '"]').forEach(function (b) {
        if (b.checked && out.indexOf(b.value) < 0) out.push(b.value);
      });
      contacts.forEach(function (h) { if (!h.disabled) out.push(h.value); });
      return out;
    }

    var timer = null;
    var seq = 0;
    function fetchLive() {
      if (!previewUrl || !live) return;
      var params = new URLSearchParams();
      values().forEach(function (v) { params.append("audience", v); });
      var mine = ++seq;
      rcj.api.get(previewUrl, params)
        .then(function (answer) {
          var data = answer.body;
          if (!answer.ok || mine !== seq) return;
          live.replaceChildren(!data.lines.length ? "nobody yet"
            : rcj.el("ul", null, data.lines.map(function (line) { return rcj.el("li", null, line); })));
          var included = {};
          (data.included || []).forEach(function (v) { included[v] = true; });
          var people = root.querySelector("[data-aud-people]");
          if (people) {
            people.querySelectorAll("[data-pl-row]").forEach(function (row) {
              var box = row.querySelector('input[type="checkbox"]');
              var on = box && included[box.value];
              row.classList.toggle("pl-covered", !!on);
              var note = row.querySelector(".aud-included");
              if (on && !note) {
                row.appendChild(rcj.el("span", { class: "pl-via aud-included" }, "already included"));
              } else if (!on && note) {
                note.remove();
              }
            });
          }
        });
    }

    function refresh() {
      root.classList.toggle("aud-everyone", ticked("everyone"));
      updateContacts();
      clearTimeout(timer);
      timer = setTimeout(fetchLive, 150);
    }

    root.addEventListener("change", function (event) {
      var box = event.target;
      if (box && box.type === "checkbox" && box.name === name) sync(box);
      refresh();
    });
    root.addEventListener("picklist:change", refresh);
    root.audienceSync = function () {
      pairs.forEach(function (p) { p[0].checked = !p[1].disabled; });
      refresh();
    };
    refresh();
  }

  // Set the ticks to ``values`` (a category's default audience), like the user doing it.
  function set(root, values) {
    var name = root.getAttribute("data-name");
    var want = {};
    (values || []).forEach(function (v) { want[v] = true; });
    root.querySelectorAll('input[type="checkbox"][name="' + name + '"]').forEach(function (b) { b.checked = !!want[b.value]; });
    var kinds = {};
    (values || []).forEach(function (v) { if (v.indexOf("c:") === 0) kinds[v.split(":")[1]] = true; });
    root.querySelectorAll("input[data-aud-contact]").forEach(function (h) {
      var disc = h.getAttribute("data-for").split(":")[2];
      var on = !kinds[disc] || !!want[h.value];
      h.disabled = !on;
    });
    root.querySelectorAll("[data-picklist]").forEach(function (list) { if (list.picklist) list.picklist.refresh(); });
    if (root.audienceSync) root.audienceSync();
    root.dispatchEvent(new Event("change", { bubbles: true }));
  }

  window.RCJAudienceTree = { set: set };
  rcj.onContent(function (part) {
    if (part.matches && part.matches("[data-audience-tree]")) setup(part);
    part.querySelectorAll("[data-audience-tree]").forEach(setup);
  });
})();
