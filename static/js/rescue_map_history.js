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
