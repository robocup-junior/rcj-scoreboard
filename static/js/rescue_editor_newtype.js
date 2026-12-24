/*
 * "New type" on the public builder: the visitor makes an element type of their own (a name, where it
 * goes, a colour, the effects the algorithms read, hand fields to fill in on each one). It is not
 * linked to any rules, goes into the map's `types` (so into the export and the draft) and never to the
 * server. The form is rendered by templates/rescue/public/_new_type.html.
 *
 * Browser: window.RCJEditor.newType.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const P = E.place;
  const GROUP = "My types"; // not translated: it is written into the map file
  const KINDS = [["text", gettext("Text")], ["number", gettext("Number")], ["tick", gettext("Yes / no")], ["choice", gettext("Choice")]];

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => node.setAttribute(k, attrs[k]));
    if (text !== undefined) node.textContent = text;
    return node;
  }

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
    const holder = box.querySelector("[data-nt-fields]");
    const error = box.querySelector("[data-nt-error]");
    const placements = Array.from(box.querySelectorAll("[data-nt-placement] button"));
    const roles = Array.from(box.querySelectorAll("[data-nt-role] button"));
    const effectBoxes = Array.from(box.querySelectorAll("[data-nt-effect]"));
    let placement = "icon";
    let role = "";
    let fields = [];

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

    function renderFields() {
      holder.replaceChildren();
      fields.forEach((f, n) => {
        const row = el("div", { class: "border rounded p-2 mb-2", "data-nt-field": "" });
        const label = el("input", { type: "text", class: "form-control form-control-sm mb-2", maxlength: "200", "aria-label": interpolate(gettext("Name of field %(number)s"), { number: n + 1 }, true), placeholder: gettext("Name of the field") });
        label.value = f.label;
        label.addEventListener("input", () => { f.label = label.value; });
        row.appendChild(label);
        const kinds = el("div", { class: "btn-group btn-group-sm mb-2", role: "group", "aria-label": interpolate(gettext("Kind of field %(number)s"), { number: n + 1 }, true) });
        KINDS.forEach(([kind, text]) => {
          const b = el("button", { type: "button", class: "btn btn-outline-secondary" + (f.kind === kind ? " active" : ""), "aria-pressed": String(f.kind === kind) }, text); // not translated
          b.addEventListener("click", () => { f.kind = kind; renderFields(); });
          kinds.appendChild(b);
        });
        row.appendChild(kinds);
        if (f.kind === "choice") {
          const options = el("textarea", { class: "form-control form-control-sm mb-2", rows: "3", "aria-label": interpolate(gettext("Options of field %(number)s"), { number: n + 1 }, true), placeholder: gettext("One option per line") });
          options.value = f.options;
          options.addEventListener("input", () => { f.options = options.value; });
          row.appendChild(options);
        }
        const show = el("input", { type: "checkbox", class: "form-check-input", id: "nt-show-" + n });
        show.checked = f.show;
        show.addEventListener("change", () => { f.show = show.checked; });
        const showLabel = el("label", { class: "form-check-label me-3", for: "nt-show-" + n }, gettext("Show on the map"));
        const remove = el("button", { type: "button", class: "btn btn-sm" }, gettext("Remove"));
        remove.addEventListener("click", () => { fields.splice(n, 1); renderFields(); });
        row.append(show, " ", showLabel, remove);
        holder.appendChild(row);
      });
    }

    box.querySelector("[data-nt-add-field]").addEventListener("click", () => {
      fields.push({ label: "", kind: "text", options: "", show: false });
      renderFields();
      const inputs = holder.querySelectorAll("input[type=text]");
      inputs[inputs.length - 1].focus();
    });

    box.querySelector("[data-nt-create]").addEventListener("click", () => {
      error.hidden = true;
      const title = name.value.trim();
      if (!title) return fail(gettext("Give the type a name."));
      if (ed.doc.types.some((t) => t.name.toLowerCase() === title.toLowerCase())) return fail(interpolate(gettext("This map already has a type called %(name)s."), { name: title }, true));
      const keys = new Set();
      const hand = [];
      for (const f of fields) {
        const label = f.label.trim();
        if (!label) return fail(gettext("Give every field a name."));
        const field = { key: slug(label, keys), label, kind: f.kind, show_on_map: f.show };
        keys.add(field.key);
        if (f.kind === "choice") {
          field.options = f.options.split("\n").map((s) => s.trim()).filter(Boolean);
          if (!field.options.length) return fail(interpolate(gettext("The field %(name)s needs at least one option, one per line."), { name: label }, true));
        }
        hand.push(field);
      }
      const taken = new Set(ed.doc.types.map((t) => t.id));
      (ed.env.library || []).forEach((g) => g.types.forEach((t) => taken.add(t.id)));
      const effects = {};
      box.querySelectorAll("[data-nt-effect]").forEach((c) => { effects[c.dataset.ntEffect] = c.checked; });
      const type = {
        id: slug(title, taken), name: title, group: GROUP, league: ed.doc.league, icon: null, placement, role,
        colour: colour.value, link: null, effects, fields: hand, source: "", hash: "",
      };
      ed.edit("new type", (d) => { P.addType(d, type); });
      ed.arm(type.id);
      name.value = "";
      fields = [];
      renderFields();
      box.open = false;
      ed.say(interpolate(gettext("%(type)s is on this map's list now. Pick a tile, wall or corner to place it."), { type: title }, true));
    });
    showRole();
    renderFields();
  }

  E.newType = { mount };
})(this);
