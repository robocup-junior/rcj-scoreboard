/**
 * Times in the browser's own zone, written like the server writes them: a 24-hour clock and
 * month names ("Sat 8 Nov 12:59"), never the browser locale's format. `zone` names the
 * browser's zone at that instant ("CET", "GMT+9"). `hhmm` writes the minutes of a day ("09:05").
 */
(function (root) {
  "use strict";
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const pad = (n) => String(n).padStart(2, "0");
  function hhmm(minutes) {
    return pad(Math.floor(minutes / 60)) + ":" + pad(minutes % 60);
  }
  function clock(date) {
    return pad(date.getHours()) + ":" + pad(date.getMinutes());
  }
  function day(date) {
    return DAYS[date.getDay()] + " " + date.getDate() + " " + MONTHS[date.getMonth()];
  }
  function stamp(date) {
    return day(date) + " " + clock(date);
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
  const api = { hhmm, clock, day, stamp, zone, whenText, clockText };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.RCJLocalTime = api;
})(globalThis);
