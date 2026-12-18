/* The judge screen designer: a control's rules (a Yes/No question that fills nothing).
 *
 * The rule set stores them as `when: [{is: true|false, do: [{op: "advance"} | {op: "add", input,
 * field?, n} | {op: "at_least" | "set", input, field?, value}]}]`. The inspector lists one row per action:
 * `{id, is, op, input, field, n}`. A field every stretch list has (Lack of progress) is one row
 * (`target.round`) and is written for each of the lists that have it. */
(function () {
  "use strict";
  var D = (window.RCJDesigner = window.RCJDesigner || {});
  var seq = 0;

  function newId() { seq += 1; return "r" + seq; }

  // The target of an action: the rule target (from the server) it belongs to.
  function targetOf(targets, input, field) {
    var f = field || null;
    for (var i = 0; i < targets.length; i++) {
      var t = targets[i];
      if (t.round ? (t.field === f && t.inputs.indexOf(input) >= 0) : (t.input === input && (t.field || null) === f)) return t;
    }
    return null;
  }

  function targetKey(t) { return t.input + "|" + (t.field || ""); }

  function findTarget(targets, key) {
    for (var i = 0; i < targets.length; i++) if (targetKey(targets[i]) === key) return targets[i];
    return null;
  }

  // The stored `when` as rows.
  function flatten(when, targets) {
    var rows = [], seen = {};
    (when || []).forEach(function (rule) {
      (rule.do || []).forEach(function (a) {
        var row = { id: newId(), is: rule.is, op: a.op, input: "", field: null, n: "" };
        if (a.op !== "advance") {
          var t = targetOf(targets, a.input, a.field);
          row.input = t ? t.input : a.input;
          row.field = t ? t.field || null : a.field || null;
          row.n = String(a.op === "add" ? a.n : a.value);
          if (t && t.round) {
            var key = [rule.is, a.op, row.field, row.n].join("|");
            if (seen[key]) return;
            seen[key] = true;
          }
        }
        rows.push(row);
      });
    });
    return rows;
  }

  function number(text) {
    return /^-?\d+$/.test(String(text).trim()) ? parseInt(text, 10) : null;
  }

  // Rows as the stored `when`, the answers in the order they first appear.
  function compile(rows, targets) {
    var groups = [];
    rows.forEach(function (row) {
      var group = groups.filter(function (g) { return g.is === row.is; })[0];
      if (!group) { group = { is: row.is, do: [] }; groups.push(group); }
      if (row.op === "advance") { group.do.push({ op: "advance" }); return; }
      var t = findTarget(targets, row.input + "|" + (row.field || ""));
      (t && t.round ? t.inputs : [row.input]).forEach(function (input) {
        var action = { op: row.op, input: input };
        if (row.field) action.field = row.field;
        action[row.op === "add" ? "n" : "value"] = number(row.n);
        group.do.push(action);
      });
    });
    return groups;
  }

  function targetLabel(targets, row) {
    var t = findTarget(targets, row.input + "|" + (row.field || ""));
    return t ? t.label : row.input;
  }

  // One rule in words, as the inspector's list and the Review of a changed rule say it.
  function sentence(row, targets, label) {
    var what = row.op === "advance" ? "Advance to the next round"
      : row.op === "add" ? "Add " + row.n + " to " + targetLabel(targets, row)
        : row.op === "at_least" ? "Raise " + targetLabel(targets, row) + " to at least " + row.n
          : "Set " + targetLabel(targets, row) + " to " + row.n;
    return "When " + label + " is " + (row.is ? "Yes" : "No") + " → " + what;
  }

  // What is wrong with a row, in a plain sentence, or "".
  function problem(row, targets) {
    if (row.op === "advance") return "";
    var t = findTarget(targets, row.input + "|" + (row.field || ""));
    if (!t) return "Choose what it changes.";
    var n = number(row.n);
    if (n === null) return "Enter a whole number.";
    if ((row.op === "set" || row.op === "at_least") && ((t.min !== null && t.min !== undefined && n < t.min) || (t.max !== null && t.max !== undefined && n > t.max))) {
      return "That is outside the limits of " + t.label + ".";
    }
    return "";
  }

  D.Rules = { newId: newId, flatten: flatten, compile: compile, sentence: sentence, problem: problem, findTarget: findTarget, targetKey: targetKey };
})();
