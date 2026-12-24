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

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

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
    return date.getDate() + " " + MONTHS[date.getMonth()] + " " + localTime.clockText(date);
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
    if (!count) return 'No options yet. Use "Import teams…".';
    if (!meta) return count + (count === 1 ? " option." : " options.");
    const leagues = (meta.leagues || []).join(", ") || "no league";
    let text =
      meta.added + (meta.added === 1 ? " team" : " teams") + " imported from " + leagues + " on " + formatWhen(new Date(meta.at));
    if (meta.region) text += ", region " + meta.region;
    if (meta.organization) text += ', organization containing "' + meta.organization + '"';
    if (meta.name) text += ', team name containing "' + meta.name + '"';
    text += ".";
    if (since) text += " " + since + (since === 1 ? " team was" : " teams were") + " added to the tournament since:";
    return text;
  }

  return { matchTeams, regionList, optionOf, applyImport, formatWhen, makeMeta, filterOfMeta, addedSince, infoLine };
});
