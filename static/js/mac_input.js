// Live MAC-address formatting for inspection module inputs (issue #66).
//
// Reformats any <input name="mac_address"> as the user types: keeps only hex
// digits, uppercases them, caps at 6 pairs, and joins the pairs with ":" so the
// field reads A1:B2:C3:D4:E5:F6. The caret is preserved across the reformat by
// counting the hex digits before the cursor, so mid-string edits and
// backspacing over a colon behave naturally.
//
// Progressive enhancement only: normalize_mac() on the server still accepts any
// separator style (or none) on save, so the field works with JS disabled.
(function () {
  "use strict";

  var MAX_PAIRS = 6;

  // Build "A1:B2:..." from arbitrary input: drop non-hex, uppercase, cap, group.
  function format(raw) {
    var hex = raw.replace(/[^0-9a-fA-F]/g, "").toUpperCase().slice(0, MAX_PAIRS * 2);
    var pairs = hex.match(/.{1,2}/g);
    return pairs ? pairs.join(":") : "";
  }

  // Index in `formatted` that sits just after `hexCount` hex digits, skipping a
  // colon if the caret lands exactly on a pair boundary (so the next typed digit
  // opens the next group rather than sitting before the colon).
  function caretAfterHex(formatted, hexCount) {
    if (hexCount <= 0) return 0;
    var seen = 0;
    for (var i = 0; i < formatted.length; i++) {
      if (formatted[i] !== ":") seen++;
      if (seen === hexCount) {
        var next = i + 1;
        if (formatted[next] === ":") next++;
        return next;
      }
    }
    return formatted.length;
  }

  function countHex(str) {
    var m = str.replace(/[^0-9a-fA-F]/g, "");
    return m.length;
  }

  function reformat(el) {
    var pos = el.selectionStart;
    var hexBefore = countHex(el.value.slice(0, pos));
    var formatted = format(el.value);
    if (formatted === el.value) return; // nothing changed; leave caret alone
    el.value = formatted;
    var caret = caretAfterHex(formatted, hexBefore);
    el.setSelectionRange(caret, caret);
  }

  function attach(el) {
    el.addEventListener("input", function () {
      reformat(el);
    });
    // Normalise any value present at load (idempotent for already-formatted MACs).
    if (el.value) {
      el.value = format(el.value);
    }
  }

  function init() {
    var inputs = document.querySelectorAll('input[name="mac_address"]');
    Array.prototype.forEach.call(inputs, attach);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
