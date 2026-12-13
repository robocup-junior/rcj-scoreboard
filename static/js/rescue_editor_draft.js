/*
 * The draft: the map on screen is kept in this browser (localStorage, one draft per map), so a closed
 * tab or a crash costs nothing. When the page opens and a draft differs from the saved map, a banner
 * offers "Restore draft" (one undoable step) or "Discard"; saving, or a map that equals the draft,
 * drops it. A leave warning asks before a page with unsaved changes is closed.
 *
 * Browser: window.RCJEditor.draft.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const PREFIX = "rcj-map-draft:";
  const DELAY = 600;

  function store() {
    try {
      return root.localStorage;
    } catch (e) {
      return null;
    }
  }

  function mount(ed, page, key) {
    const banner = page.querySelector("[data-draft-banner]");
    const when = page.querySelector("[data-draft-when]");
    const ls = store();
    const at = PREFIX + key;
    let timer = null;
    let leaving = false;

    function read() {
      if (!ls) return null;
      try {
        const found = JSON.parse(ls.getItem(at));
        return found && found.doc ? found : null;
      } catch (e) {
        return null;
      }
    }

    function drop() {
      if (ls) ls.removeItem(at);
      if (banner) banner.hidden = true;
    }

    function write() {
      if (!ls || ed.locked) return;
      if (!ed.dirty()) {
        ls.removeItem(at);
        return;
      }
      try {
        ls.setItem(at, JSON.stringify({ doc: ed.doc, at: new Date().toISOString() }));
      } catch (e) {
        ed.say("This browser has no room to keep a draft. Save the map to keep your work.", true);
      }
    }

    function remember() {
      clearTimeout(timer);
      timer = setTimeout(write, DELAY);
    }

    const found = read();
    if (found && banner && !ed.locked) {
      if (D.stable(found.doc) === D.stable(ed.doc)) {
        drop();
      } else {
        banner.hidden = false;
        if (when) when.textContent = new Date(found.at).toLocaleString();
        banner.querySelector("[data-draft-restore]").addEventListener("click", () => {
          ed.replace(found.doc, "restore draft");
          banner.hidden = true;
          ed.say("The draft is back. Save the map to keep it.");
        });
        banner.querySelector("[data-draft-discard]").addEventListener("click", () => {
          drop();
          ed.say("The draft is gone.");
        });
      }
    }

    ["change", "live"].forEach((n) => ed.on(n, remember));
    root.addEventListener("pagehide", write);
    root.addEventListener("beforeunload", (ev) => {
      if (leaving || !ed.dirty() || ed.locked) return;
      write();
      ev.preventDefault();
      ev.returnValue = "";
    });
    ed.leave = () => { leaving = true; };
    ed.stay = () => { leaving = false; };
    ed.draftDrop = drop;
    return { read, write, drop };
  }

  E.draft = { mount, PREFIX };
})(this);
