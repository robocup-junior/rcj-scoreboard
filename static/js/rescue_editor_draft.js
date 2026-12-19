/*
 * The draft: the map on screen is kept in this browser (localStorage, one draft per map), so a closed
 * tab or a crash costs nothing. When the page opens and a draft differs from the saved map, a banner
 * offers "Restore draft" (one undoable step) or "Discard"; saving, or a map that equals the draft,
 * drops it. A leave warning asks before a page with unsaved changes is closed.
 *
 * The public builder (`options.keep`) has no saved map to compare with: the last map stays in the
 * browser until it is cleared on purpose (a map that differs from the blank one is always kept), it
 * opens again by itself, and the draft remembers whether the map was exported (`saved`), so only
 * changes since the last export warn on leaving. The document kept is `ed.snapshot()` (the form's
 * name and the rest, not only the drawing).
 *
 * Browser: window.RCJEditor.draft.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const PREFIX = "rcj-map-draft:";
  const DELAY = 600;

  function whenText(iso) {
    const when = new Date(iso);
    return root.RCJLocalTime.stamp(when) + " " + root.RCJLocalTime.zone(when);
  }

  function store() {
    try {
      return root.localStorage;
    } catch (e) {
      return null;
    }
  }

  function mount(ed, page, key, options) {
    const banner = page.querySelector("[data-draft-banner]");
    const token = page.querySelector('[data-builder-form] input[name="token"]');
    const when = page.querySelector("[data-draft-when]");
    const ls = store();
    const at = PREFIX + key;
    const keep = !!(options && options.keep);
    const snapshot = () => (keep ? ed.snapshot() : ed.doc);
    const blank = keep ? D.stable(snapshot()) : "";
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
      if (keep ? D.stable(snapshot()) === blank : !ed.dirty()) {
        ls.removeItem(at);
        return;
      }
      try {
        ls.setItem(at, JSON.stringify({ doc: snapshot(), token: token?.value, at: new Date().toISOString(), saved: !ed.dirty() }));
      } catch (e) {
        ed.say("This browser has no room to keep a draft. Save the map to keep your work.", true);
      }
    }

    function remember() {
      clearTimeout(timer);
      timer = setTimeout(write, DELAY);
    }

    const found = read();
    // A draft of another version of the format (kept by an older page) is not opened.
    if (found && keep && (found.doc.format !== ed.doc.format || found.doc.version !== ed.doc.version || found.doc.league !== ed.doc.league)) {
      drop();
    } else if (found && keep) {
      ed.replace(found.doc, "restore draft");
      if (found.saved) ed.markSaved();
      ed.say("Your last map, from " + whenText(found.at) + ", is open again. It is kept in this browser only.");
    } else if (found && banner && !ed.locked) {
      if (D.stable(found.doc) === D.stable(ed.doc)) {
        drop();
      } else {
        banner.hidden = false;
        if (when) when.textContent = whenText(found.at);
        banner.querySelector("[data-draft-restore]").addEventListener("click", () => {
          // The draft belongs to the revision it was drawn on, not the one just loaded.
          if (token) token.value = found.token || "";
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
    ed.draftWrite = write;
    return { read, write, drop };
  }

  E.draft = { mount, PREFIX };
})(this);
