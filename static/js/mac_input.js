// Live MAC-address formatting for <input name="mac_address">: keep hex digits,
// uppercase, cap at 6 pairs, join with ":" and preserve the caret across the
// reformat. The server normalises any separator style, so this is optional.
(function () {
  "use strict";

  var MAX_PAIRS = 6;

  function format(raw) {
    var hex = raw.replace(/[^0-9a-fA-F]/g, "").toUpperCase().slice(0, MAX_PAIRS * 2);
    var pairs = hex.match(/.{1,2}/g);
    return pairs ? pairs.join(":") : "";
  }

  // Caret index just after `hexCount` hex digits, skipping a colon on a pair
  // boundary so the next typed digit opens the next group.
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
    return str.replace(/[^0-9a-fA-F]/g, "").length;
  }

  function reformat(el) {
    var pos = el.selectionStart;
    var hexBefore = countHex(el.value.slice(0, pos));
    var formatted = format(el.value);
    if (formatted === el.value) return;
    el.value = formatted;
    var caret = caretAfterHex(formatted, hexBefore);
    el.setSelectionRange(caret, caret);
  }

  function attach(el) {
    el.addEventListener("input", function () { reformat(el); });
    if (el.value) el.value = format(el.value);
  }

  function init() {
    var inputs = document.querySelectorAll('input[name="mac_address"]');
    Array.prototype.forEach.call(inputs, attach);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
