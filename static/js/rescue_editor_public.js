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

    const fieldList = root.RCJRescueFields.mount({
      holder,
      addButton: box.querySelector("[data-nt-add-field]"),
      fields,
      rowAttr: "data-nt-field",
      idPrefix: "nt-show-",
      inputClass: "form-control form-control-sm",
      removeClass: "btn btn-sm",
      showKey: "show",
      optionsAsArray: false,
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
      fieldList.reset();
      box.open = false;
      ed.say(interpolate(gettext("%(type)s is on this map's list now. Pick a tile, wall or corner to place it."), { type: title }, true));
    });
    showRole();
  }

  E.newType = { mount };
})(this);

/*
 * The public builder's own buttons (`environment.public`, /service/): the map lives in the browser,
 * nothing is saved on the server.
 *
 *   Export JSON   downloads the map on screen as an `rcj-rescue-map` file; changes since then warn on leaving.
 *   Import JSON   reads a file in the browser, has the server check it (`checkUrl`: the same reader a
 *                 tournament import uses; it answers the map as the builder opens it, or the first problem)
 *                 and asks first when the map on screen has changes that were not exported.
 *   New map       asks, then drops the kept draft and opens the blank map.
 *   PNG, targets  post the map to the server, which draws it and stores nothing; the answer is downloaded.
 *   New type     (rescue_editor_newtype.js) a type of the visitor's own, kept in the map.
 *
 * Browser: window.RCJEditor.publicTools.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const MAX_BYTES = 4000000; // what the server reads a file up to (rescue/maps/format.py MAX_BYTES)

  function download(blob, name) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function fileName(name) {
    return (String(name || "").replace(/[\\/:*?"<>|]+/g, "-").trim() || "map");
  }

  function mount(ed, page, env, hooks) {
    const form = page.querySelector("[data-builder-form]");
    const token = () => form.querySelector("[name=csrfmiddlewaretoken]").value;
    const button = (sel) => page.querySelector(sel);

    // --- keep the name and the victims in the draft too ---------------------------
    let timer = null;
    form.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => ed.draftWrite(), 600);
    });

    // --- export -------------------------------------------------------------------------------------
    button("[data-public-export]").addEventListener("click", () => {
      const d = ed.snapshot();
      download(new Blob([JSON.stringify(d, null, 2) + "\n"], { type: "application/json" }), fileName(d.name) + ".json");
      ed.markSaved();
      ed.draftWrite();
      ed.say(gettext("The map is exported. Import it here, or on a tournament's Maps page, to open it again."));
    });

    // --- import -------------------------------------------------------------------------------------
    const file = button("[data-public-file]");
    button("[data-public-import]").addEventListener("click", () => file.click());
    file.addEventListener("change", async () => {
      const picked = file.files[0];
      file.value = "";
      if (!picked) return;
      if (picked.size > MAX_BYTES) {
        ed.say(gettext("This file is too large to be a map."), true);
        return;
      }
      const body = new FormData();
      body.append("csrfmiddlewaretoken", token());
      body.append("definition_json", await picked.text());
      let answer;
      try {
        const res = await fetch(env.checkUrl, { method: "POST", body, credentials: "same-origin" });
        answer = await res.json();
      } catch (e) {
        ed.say(gettext("The file could not be checked. Are you online?"), true);
        return;
      }
      if (!answer.ok) {
        ed.say(interpolate(gettext("This file can't be opened: %(reason)s"), { reason: answer.error }, true), true);
        return;
      }
      if (answer.document.league !== ed.doc.league) {
        ed.say(answer.document.league === "line"
          ? gettext("This is a line map. Open the line builder for it.")
          : gettext("This is a maze map. Open the maze builder for it."), true);
        return;
      }
      const open = () => {
        ed.replace(answer.document, "import");
        ed.markSaved();
        ed.draftWrite();
        ed.say(interpolate(gettext("Opened %(name)s."), { name: answer.document.name || picked.name }, true));
      };
      if (ed.dirty()) {
        root.rcjConfirm(gettext("The map on screen has changes you have not exported. Opening this file replaces it. You can undo that with Undo."), open, gettext("Open the file"), { danger: true });
      } else {
        open();
      }
    });

    // --- a new map ----------------------------------------------------------------------------------
    button("[data-public-new]").addEventListener("click", () => {
      const fresh = () => {
        ed.draftDrop();
        ed.replace(D.clone(hooks.blank), "new map");
        ed.markSaved();
        ed.say(gettext("A new map."));
      };
      if (ed.dirty() || D.stable(ed.doc) !== D.stable(hooks.blank)) {
        root.rcjConfirm(gettext("Start a new map? The map on screen is kept only in this browser; what you have not exported is lost."), fresh, gettext("Start a new map"), { danger: true });
      } else {
        fresh();
      }
    });

    // --- a picture and the targets: the server draws what it is given and keeps nothing ----------------
    async function render(url, extra, name) {
      const body = new FormData();
      body.append("csrfmiddlewaretoken", token());
      body.append("definition_json", JSON.stringify(ed.snapshot()));
      Object.keys(extra).forEach((k) => body.append(k, extra[k]));
      try {
        const res = await fetch(url, { method: "POST", body, credentials: "same-origin" });
        if (!res.ok) {
          ed.say(await res.text(), true);
          return;
        }
        download(await res.blob(), name);
      } catch (e) {
        ed.say(gettext("That could not be made. Are you online?"), true);
      }
    }
    button("[data-public-png]").addEventListener("click", () => {
      render(env.pngUrl, { floor: ed.floor }, fileName(ed.snapshot().name) + "-floor-" + (ed.floor + 1) + ".png");
    });
    const targets = button("[data-public-targets]");
    if (targets) {
      targets.addEventListener("click", () => render(env.targetsUrl, {}, fileName(ed.snapshot().name) + "-cognitive-targets.pdf"));
    }

    E.newType.mount(ed, page);
  }

  E.publicTools = { mount };
})(this);
