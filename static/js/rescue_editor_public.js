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
