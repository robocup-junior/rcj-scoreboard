/** Browser-local times for deadlines, hand-ins and imports. UTC conversion can change the day. */
(function (root) {
  "use strict";
  const pad = (n) => String(n).padStart(2, "0");
  function clock(date) {
    return pad(date.getHours()) + ":" + pad(date.getMinutes());
  }
  function stamp(date) {
    return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate()) + " " + clock(date);
  }
  if (typeof module !== "undefined" && module.exports) module.exports = { clock, stamp };
  else root.RCJLocalTime = { clock, stamp };
})(globalThis);
