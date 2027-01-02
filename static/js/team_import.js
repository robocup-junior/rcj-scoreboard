/**
 * The logic of the "Import teams..." dialog of a choice question (P-M12, MAT-27 a, MAT-28 a).
 *
 * No DOM in here, so it runs in the page (``window.TeamImport``) and under node (the tests).
 * A team is ``{id, name, league, regions: [], organizations: []}``; a filter ``f`` is
 * ``{leagues: [abbrev], region, organization, name}``. The imported options are a copy: they
 * carry the team's id and league, and ``meta`` (the filter, the time and the ids that matched)
 * is what the re-import hint reads later.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(require("./local_time.js"));
  else root.TeamImport = factory(root.RCJLocalTime);
})(typeof self !== "undefined" ? self : this, function (localTime) {
  "use strict";

  // local_time.js, loaded first, brings the gettext functions under node.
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

  function contains(text, part) {
    return String(text || "").toLowerCase().indexOf(String(part || "").toLowerCase()) >= 0;
  }

  /** The teams ``f`` lets through: an unticked league never matches, the rest narrow it. */
  function matchTeams(teams, f) {
    const leagues = f.leagues || [];
    return teams.filter(
      (t) =>
        leagues.indexOf(t.league) >= 0 &&
        (!f.region || (t.regions || []).indexOf(f.region) >= 0) &&
        (!f.organization || (t.organizations || []).some((o) => contains(o, f.organization))) &&
        (!f.name || contains(t.name, f.name))
    );
  }

  /** The regions the region list offers: every region of every team, sorted. */
  function regionList(teams) {
    const seen = {};
    teams.forEach((t) => (t.regions || []).forEach((r) => (seen[r] = 1)));
    return Object.keys(seen).sort();
  }

  function optionOf(team) {
    return { key: "t" + team.id, label: team.name, team_id: team.id, league: team.league };
  }

  /**
   * The list after an import. "replace" starts from nothing; "add" keeps the list and skips the
   * teams already in it. Options typed by hand are kept by "add" and dropped by "replace".
   * Returns ``{options, added}``.
   */
  function applyImport(current, picked, mode) {
    const options = mode === "add" ? current.map((o) => ({ ...o })) : [];
    const have = {};
    options.forEach((o) => (have[o.key] = 1));
    let added = 0;
    picked.forEach((team) => {
      const option = optionOf(team);
      if (have[option.key]) return;
      have[option.key] = 1;
      options.push(option);
      added += 1;
    });
    return { options, added };
  }

  /** "5 Nov 14:20 CET", in the browser's zone */
  function formatWhen(date) {
    return interpolate(pgettext("date format", "%(day)s %(month)s %(time)s"), {
      day: date.getDate(), month: MONTHS[date.getMonth()], time: localTime.clockText(date),
    }, true);
  }

  /** What an import leaves on the question: its filter, when, how many it added and the ids that matched. */
  function makeMeta(filter, matched, when, added) {
    return {
      at: when.toISOString(),
      added: added,
      leagues: (filter.leagues || []).slice(),
      region: filter.region || "",
      organization: filter.organization || "",
      name: filter.name || "",
      matched: matched.map((t) => t.id),
    };
  }

  function filterOfMeta(meta) {
    return {
      leagues: meta.leagues || [],
      region: meta.region || "",
      organization: meta.organization || "",
      name: meta.name || "",
    };
  }

  /** How many teams match the import's filter now that did not match then. */
  function addedSince(teams, meta) {
    if (!meta) return 0;
    const then = {};
    (meta.matched || []).forEach((id) => (then[id] = 1));
    return matchTeams(teams, filterOfMeta(meta)).filter((t) => !then[t.id]).length;
  }

  /** The line under the options: what was imported, and the re-import hint when teams came since. */
  function infoLine(count, meta, since) {
    if (!count) return gettext('No options yet. Use "Import teams…".');
    if (!meta) return interpolate(ngettext("%(count)s option.", "%(count)s options.", count), { count }, true);
    const parts = [
      interpolate(
        ngettext(
          "%(count)s team imported from %(leagues)s on %(when)s",
          "%(count)s teams imported from %(leagues)s on %(when)s",
          meta.added),
        {
          count: meta.added,
          leagues: (meta.leagues || []).join(", ") || gettext("no league"),
          when: formatWhen(new Date(meta.at)),
        }, true),
    ];
    if (meta.region) parts.push(interpolate(gettext("region %(region)s"), { region: meta.region }, true));
    if (meta.organization) {
      parts.push(interpolate(gettext('organization containing "%(text)s"'), { text: meta.organization }, true));
    }
    if (meta.name) parts.push(interpolate(gettext('team name containing "%(text)s"'), { text: meta.name }, true));
    const text = parts.join(", ") + ".";
    if (!since) return text;
    return text + " " + interpolate(
      ngettext(
        "%(count)s team was added to the tournament since:",
        "%(count)s teams were added to the tournament since:",
        since),
      { count: since }, true);
  }

  return { matchTeams, regionList, optionOf, applyImport, formatWhen, makeMeta, filterOfMeta, addedSince, infoLine };
});
