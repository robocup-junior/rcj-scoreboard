/*
 * "New type" on the public builder: the visitor makes an element type of their own (a name, where it
 * goes, a colour, the effects the algorithms read). It is not linked to any rules, goes into the map's `types` (so into the export and the draft) and never to the
 * server. The form is rendered by templates/rescue/public/_new_type.html.
 *
 * Browser: window.RCJEditor.newType.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const P = E.place;
  const GROUP = "My types";

  // `text` as an id nobody in `taken` has: "my cone" -> "my-cone", "my-cone-2", ...
  function slug(text, taken) {
    const base = text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 50) || "type";
    let id = base;
    for (let n = 2; taken.has(id); n += 1) id = base + "-" + n;
    return id;
  }

  function mount(ed, page) {
    const box = page.querySelector("[data-new-type]");
    const name = box.querySelector("[data-nt-name]");
    const colour = box.querySelector("[data-nt-colour]");
    const error = box.querySelector("[data-nt-error]");
    const placements = Array.from(box.querySelectorAll("[data-nt-placement] button"));
    const roles = Array.from(box.querySelectorAll("[data-nt-role] button"));
    const effectBoxes = Array.from(box.querySelectorAll("[data-nt-effect]"));
    let placement = "icon";
    let role = "";

    function fail(text) {
      error.textContent = text;
      error.hidden = false;
      return false;
    }

    // A role or effect with data-placements (rescue/elements/schema.py: the scope registries, drawn from
    // the server) is on only for those placements; off, its reason shows beside it.
    const allowed = (o) => !o.dataset.placements || o.dataset.placements.split(" ").includes(placement);

    function showRole() {
      if (roles.some((o) => o.dataset.value === role && !allowed(o))) role = "";
      roles.forEach((o) => {
        o.classList.toggle("active", o.dataset.value === role);
        o.setAttribute("aria-pressed", String(o.dataset.value === role));
        o.disabled = !!o.dataset.value && !allowed(o);
      });
      effectBoxes.forEach((c) => {
        c.disabled = !allowed(c);
        if (c.disabled) c.checked = false;
        const reason = c.closest("div").querySelector("[data-nt-reason]");
        if (reason) reason.hidden = !c.disabled;
      });
    }
    roles.forEach((b) => b.addEventListener("click", () => { role = b.dataset.value; showRole(); }));

    placements.forEach((b) => b.addEventListener("click", () => {
      placement = b.dataset.value;
      showRole();
      placements.forEach((o) => {
        o.classList.toggle("active", o === b);
        o.setAttribute("aria-pressed", String(o === b));
      });
    }));

    box.querySelector("[data-nt-create]").addEventListener("click", () => {
      error.hidden = true;
      const title = name.value.trim();
      if (!title) return fail("Give the type a name.");
      if (ed.doc.types.some((t) => t.name.toLowerCase() === title.toLowerCase())) return fail("This map already has a type called " + title + ".");
      const taken = new Set(ed.doc.types.map((t) => t.id));
      (ed.env.library || []).forEach((g) => g.types.forEach((t) => taken.add(t.id)));
      const effects = {};
      box.querySelectorAll("[data-nt-effect]").forEach((c) => { effects[c.dataset.ntEffect] = c.checked; });
      const type = {
        id: slug(title, taken), name: title, group: GROUP, league: ed.doc.league, icon: null, placement, role,
        colour: colour.value, link: null, effects, fields: [], source: "", hash: "",
      };
      ed.edit("new type", (d) => { P.addType(d, type); });
      ed.arm(type.id);
      name.value = "";
      box.open = false;
      ed.say(title + " is on this map's list now. Pick a tile, wall or corner to place it.");
    });
    showRole();
  }

  E.newType = { mount };
})(this);
