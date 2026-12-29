/*
 * One undo / redo stack for every edit a map builder makes (walls, tiles, elements, attributes,
 * pastes, a resize). It keeps snapshots: the text of the whole map before each edit. No DOM.
 *
 * Browser: window.RCJMapHistory. Node: require.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.RCJMapHistory = factory();
})(this, function () {
  "use strict";

  function create(limit) {
    const max = limit || 200;
    let undone = [];
    let redone = [];
    return {
      // An edit is about to happen (or just happened to a map that was `before`).
      record(before) {
        undone.push(before);
        if (undone.length > max) undone.shift();
        redone = [];
      },
      // The map to go back to, given the map as it is now (null: nothing to undo).
      undo(current) {
        if (!undone.length) return null;
        redone.push(current);
        return undone.pop();
      },
      redo(current) {
        if (!redone.length) return null;
        undone.push(current);
        return redone.pop();
      },
      canUndo: () => undone.length > 0,
      canRedo: () => redone.length > 0,
      clear() { undone = []; redone = []; },
    };
  }

  return { create };
});

/*
 * The editor core's state: the document, the floor, the tool, the selection, the one undo stack. It
 * knows nothing about the screen; the view, the tools, the inspector, the checks and the draft are
 * modules that listen to its events and edit through it.
 *
 * `environment` (what the page hands in, the same for the tournament's builder and the public one):
 * { league, types (what a blank map starts with), library ([{group, types}] the Add type picker
 * offers), ruleSet (is one attached: false on the public builder, with `public` true, no inputs and
 * every tile design usable), locked, inputs (the linked inputs' map-side fields), ruleInputs,
 * tileLabels (the label filter), palette, ... }.
 *
 * Events: change (the document changed: label), live (during a drag: the document changed, no undo
 * step yet), select, tool, floor, view (zoom or pan), marks, say.
 *
 * Browser: window.RCJEditor.create.
 */
(function (root) {
  "use strict";

  const E = (root.RCJEditor = root.RCJEditor || {});
  const D = E.doc;
  const LOCKED = gettext("This map has judged runs, so it can't be changed. Duplicate it to change it.");

  function create(env, doc) {
    const listeners = {};
    const history = root.RCJMapHistory.create(200);
    const ed = {
      env,
      doc,
      league: doc.league,
      floor: 0,
      tool: "select",
      armed: null, // the type id (the element tool) the next click places
      armedDesign: null, // the design id (tile tool)
      selection: null, // {kind: "element", id} | {kind: "tile", tile} | {kind: "region", z, x0, y0, x1, y1}
      marks: { elements: new Set(), tiles: new Set(), problems: [] },
      locked: !!env.locked,
      version: 0,
      // `unsaved`: the page shows something the stored map does not (rescue/views/maps.py).
      savedText: env.unsaved ? "" : D.stable(doc),
      history,
      drag: null,
    };
    let derived = { version: -1 };

    ed.on = (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); };
    ed.emit = (name, ...args) => { (listeners[name] || []).forEach((fn) => fn(...args)); };
    ed.say = (text, isError) => ed.emit("say", text, !!isError);

    // What is worked out from the document and cached until it changes (version).
    ed.derived = (name, compute) => {
      if (derived.version !== ed.version) derived = { version: ed.version };
      if (!(name in derived)) derived[name] = compute(ed.doc);
      return derived[name];
    };

    ed.types = () => D.typesOf(ed.doc);
    ed.type = (id) => D.typesOf(ed.doc)[id] || null;

    // A floor taken off (or an undo of one added) must not leave the view on a floor that is gone.
    function clampFloor() {
      if (ed.floor >= ed.doc.size.floors) ed.floor = ed.doc.size.floors - 1;
    }

    function swapIn(text) {
      ed.doc = JSON.parse(text);
      clampFloor();
      ed.version += 1;
    }

    function guard() {
      if (ed.locked) {
        ed.say(LOCKED, true);
        return false;
      }
      return true;
    }

    // A Line map's start follows its start tiles after every edit (a paste, a floor taken off).
    function syncStart() {
      if (ed.doc.league === "line") E.line.syncStart(ed.doc);
    }

    // One undoable change: fn(document) may throw a PlacementError (the map is left as it was and the
    // sentence is shown). Returns whether the map changed.
    ed.edit = (label, fn) => {
      if (!guard()) return false;
      const before = JSON.stringify(ed.doc);
      let result;
      try {
        result = fn(ed.doc);
        syncStart();
      } catch (error) {
        if (!(error instanceof D.PlacementError)) throw error;
        swapIn(before);
        ed.say(error.message, true);
        return false;
      }
      const after = JSON.stringify(ed.doc);
      if (after === before) return false;
      history.record(before);
      ed.version += 1;
      clampFloor();
      ed.emit("change", label, result);
      return true;
    };

    // A drag is one undo step: begin(), several live() calls, end().
    ed.begin = () => {
      if (!guard()) return false;
      ed.drag = { before: JSON.stringify(ed.doc), failed: null };
      return true;
    };

    ed.live = (fn) => {
      if (!ed.drag) return false;
      const keep = JSON.stringify(ed.doc);
      try {
        fn(ed.doc);
        syncStart();
      } catch (error) {
        if (!(error instanceof D.PlacementError)) throw error;
        swapIn(keep);
        if (ed.drag.failed !== error.message) ed.say(error.message, true);
        ed.drag.failed = error.message;
        return false;
      }
      if (JSON.stringify(ed.doc) !== keep) {
        ed.version += 1;
        ed.emit("live");
        return true;
      }
      return false;
    };

    ed.end = (label) => {
      const drag = ed.drag;
      ed.drag = null;
      if (!drag) return false;
      if (JSON.stringify(ed.doc) === drag.before) return false;
      history.record(drag.before);
      clampFloor();
      ed.emit("change", label || "edit");
      return true;
    };

    // Throw away what a drag did (Esc while dragging).
    ed.cancel = () => {
      if (!ed.drag) return;
      swapIn(ed.drag.before);
      ed.drag = null;
      ed.emit("change", "cancel");
    };

    function stepBack(text) {
      swapIn(text);
      if (ed.floor >= ed.doc.size.floors) ed.floor = ed.doc.size.floors - 1;
      if (ed.selection && ed.selection.kind === "element" && !ed.doc.elements.some((e) => e.id === ed.selection.id)) ed.selection = null;
      ed.emit("change", "history");
      ed.emit("select");
    }

    ed.undo = () => {
      if (!guard()) return;
      const text = history.undo(JSON.stringify(ed.doc));
      if (text === null) ed.say(gettext("Nothing to undo."));
      else stepBack(text);
    };

    ed.redo = () => {
      if (!guard()) return;
      const text = history.redo(JSON.stringify(ed.doc));
      if (text === null) ed.say(gettext("Nothing to redo."));
      else stepBack(text);
    };

    // A whole new document (a restored draft): one undo step back to what was on screen.
    ed.replace = (next, label) => {
      if (!guard()) return;
      history.record(JSON.stringify(ed.doc));
      // An older draft can hold the other league type: a league's map keeps its own.
      if (!env.public) next.league_type = ed.doc.league_type;
      ed.doc = next;
      syncStart();
      ed.version += 1;
      if (ed.floor >= next.size.floors) ed.floor = 0;
      ed.selection = null;
      ed.emit("change", label || "replace");
      ed.emit("select");
    };

    ed.dirty = () => D.stable(ed.doc) !== ed.savedText;
    ed.markSaved = () => { ed.savedText = D.stable(ed.doc); };

    ed.setTool = (tool, armed) => {
      ed.tool = tool;
      if (armed !== undefined) ed.armed = armed;
      ed.emit("tool");
    };

    ed.arm = (typeId) => {
      const type = ed.type(typeId);
      if (!type) return;
      ed.armed = typeId;
      ed.tool = "element";
      ed.emit("tool");
    };

    ed.armDesign = (designId) => {
      ed.armedDesign = designId;
      ed.tool = "tile";
      ed.emit("tool");
    };

    ed.setFloor = (z) => {
      const next = Math.max(0, Math.min(ed.doc.size.floors - 1, z));
      if (next === ed.floor) return;
      ed.floor = next;
      if (ed.selection && ed.selection.kind === "region" && ed.selection.z !== next) ed.selection = null;
      ed.emit("floor");
      ed.emit("select");
    };

    ed.select = (selection) => {
      ed.selection = selection;
      ed.emit("select");
    };

    ed.setMarks = (marks) => {
      ed.marks = marks;
      ed.emit("marks");
    };

    ed.element = (id) => ed.doc.elements.find((e) => e.id === id) || null;

    return ed;
  }

  E.create = create;
  E.LOCKED = LOCKED;
})(this);
