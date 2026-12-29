/**
 * Adds the viewer's own reading to every `.deadline[data-deadline]` span when their zone
 * differs from the zone the deadline is shown in (P-M13): "Fri 7 Nov 23:59 AoE" becomes
 * "Fri 7 Nov 23:59 AoE · Sat 8 Nov 12:59 your time". `data-zone-offset` is the shown zone's
 * UTC offset in minutes at that instant; nothing changes when it equals the browser's.
 * A span with a `title` (the server explains AoE there) also gets the viewer's reading in
 * its tooltip, whatever their zone.
 */
(function (root) {
  "use strict";
  const localTime = typeof module !== "undefined" && module.exports ? require("./local_time.js") : root.RCJLocalTime;

  /** `{suffix, title}` for one deadline; `null` when `iso` is not a date. */
  function reading(iso, shownOffset, title) {
    const when = new Date(iso);
    if (isNaN(when.getTime())) return null;
    const local = localTime.stamp(when);
    const yours = interpolate(gettext("%(time)s your time"), { time: local }, true);
    const explained = interpolate(
      gettext("In your time zone (%(zone)s): %(time)s."),
      { zone: localTime.zone(when), time: local },
      true
    );
    return {
      suffix: -when.getTimezoneOffset() === shownOffset ? "" : " · " + yours,
      title: title ? title + " " + explained : "",
    };
  }

  function init() {
    document.querySelectorAll(".deadline[data-deadline]").forEach(function (node) {
      if (node.dataset.localized) return; // a page swapped in later scans the document again
      node.dataset.localized = "1";
      const shown = reading(node.dataset.deadline, parseInt(node.dataset.zoneOffset, 10), node.title);
      if (!shown) return;
      if (shown.title) node.title = shown.title;
      if (shown.suffix) node.appendChild(document.createTextNode(shown.suffix));
    });
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { reading };
    return;
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  document.addEventListener("content:swapped", init); // a page swapped in by tab_swap.js
})(globalThis);
