/**
 * Times in the browser's own zone, written like the server writes them: a 24-hour clock and
 * month names ("Sat 8 Nov 12:59"), never the browser locale's format. `zone` names the
 * browser's zone at that instant ("CET", "GMT+9").
 */
(function (root) {
  "use strict";
  if (typeof module !== "undefined" && module.exports) require("./i18n.js");
  const DAYS = [
    pgettext("abbreviated weekday", "Sun"),
    pgettext("abbreviated weekday", "Mon"),
    pgettext("abbreviated weekday", "Tue"),
    pgettext("abbreviated weekday", "Wed"),
    pgettext("abbreviated weekday", "Thu"),
    pgettext("abbreviated weekday", "Fri"),
    pgettext("abbreviated weekday", "Sat"),
  ];
  const MONTHS = [
    pgettext("abbreviated month", "Jan"),
    pgettext("abbreviated month", "Feb"),
    pgettext("abbreviated month", "Mar"),
    pgettext("abbreviated month", "Apr"),
    pgettext("abbreviated month", "May"),
    pgettext("abbreviated month", "Jun"),
    pgettext("abbreviated month", "Jul"),
    pgettext("abbreviated month", "Aug"),
    pgettext("abbreviated month", "Sep"),
    pgettext("abbreviated month", "Oct"),
    pgettext("abbreviated month", "Nov"),
    pgettext("abbreviated month", "Dec"),
  ];
  const pad = (n) => String(n).padStart(2, "0");
  function clock(date) {
    return pad(date.getHours()) + ":" + pad(date.getMinutes());
  }
  function stamp(date) {
    return interpolate(pgettext("date format", "%(weekday)s %(day)s %(month)s %(time)s"), {
      weekday: DAYS[date.getDay()],
      day: date.getDate(),
      month: MONTHS[date.getMonth()],
      time: clock(date),
    }, true);
  }
  function zone(date) {
    const part = new Intl.DateTimeFormat("en-GB", { timeZoneName: "short" })
      .formatToParts(date)
      .find((p) => p.type === "timeZoneName");
    return part ? part.value : "";
  }
  /** An instant (ISO text or milliseconds) with its zone: "Sat 8 Nov 12:59 CET". */
  function whenText(value) {
    const date = new Date(value);
    return stamp(date) + " " + zone(date);
  }
  /** The same without the day: "12:59 CET". */
  function clockText(value) {
    const date = new Date(value);
    return clock(date) + " " + zone(date);
  }
  const api = { clock, stamp, zone, whenText, clockText };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.RCJLocalTime = api;
})(globalThis);
