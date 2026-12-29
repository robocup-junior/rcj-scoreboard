// The gettext functions for scripts. On a page in another language, base.html loads that
// language's texts first, which define the same names; in English the text is the key.
(function (root) {
  "use strict";
  if (root.gettext) return;
  root.gettext = function (text) { return text; };
  root.pgettext = function (context, text) { return text; };
  root.ngettext = function (one, many, count) { return count === 1 ? one : many; };
  root.npgettext = function (context, one, many, count) { return count === 1 ? one : many; };
  root.interpolate = function (format, values, named) {
    return named
      ? format.replace(/%\((\w+)\)s/g, function (match, name) { return String(values[name]); })
      : format.replace(/%s/g, function () { return String(values.shift()); });
  };
})(globalThis);
