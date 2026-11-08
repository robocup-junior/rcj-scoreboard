"""Turn a CatiGoal event into the input of ``replay_catigoal`` (#385).

The input is plain JSON (``FORMAT``): the event's leagues, teams, fields, referees, and per
league the stages CatiGoal ran, each match with its time, field, referees and result, and
the standings CatiGoal published after each stage. ``build_replay_input`` makes it from
CatiGoal's public read API (``/rest/v1/<SLUG>/{leagues,matches}``) plus the public standings
pages (``/<SLUG>/standings?league=..&league_stage=..``); ``anonymise`` replaces every name so
the result can be committed as a test fixture.

CatiGoal has no notion of a stage *format*. Stages are classified from their matches:

- ``swiss_round``: one stage per round, every league team at most once, no group name.
  Consecutive rounds become one Swiss stage here.
- ``final_and_third``: two matches between four teams after Swiss rounds (German Open
  "Finals": 1st v 2nd for the title, 3rd v 4th for third place, no semi-finals).
- ``round_robin``: stages with a group name ("Group 1"). Consecutive stages over the same
  teams ("Hinrunde"/"Rückrunde") become one round robin with two legs.

Matches without two teams are CatiGoal byes (Swiss) or calendar placeholders (interviews,
presentations). A league with no played two-team match is listed under ``out_of_scope``.

Results missing from the matches feed (CatiGoal only publishes some) are recovered from the
published standings: a Swiss round's goals are the difference between the cumulative
standings before and after it, a final's come from its own one-match table. Such matches
carry ``"result_source": "standings"``.
"""

from __future__ import annotations

import html
import re
from collections import Counter, OrderedDict

FORMAT = "rcj-scoreboard/catigoal-replay/1"

_TBODY_RE = re.compile(r"(?s)<tbody[^>]*>(.*?)</tbody>")
_TR_RE = re.compile(r"(?s)<tr[^>]*>(.*?)</tr>")
_TD_RE = re.compile(r"(?s)<td[^>]*>(.*?)</td>")
_TEAM_LINK_RE = re.compile(r"team=(\d+)")


class ReplayInputError(ValueError):
    pass


def _text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse_standings_html(page):
    """Rows of a public CatiGoal standings page, in page order.

    Stage pages have ``#, team, affiliation, matches, W/D/L, points, scored, conceded,
    diff, rank, qualification``; the league page (the seeding list) only team and
    qualification, so its rows carry just ``team_id``.
    """
    body = _TBODY_RE.search(page)
    if body is None:
        return []
    rows = []
    for tr in _TR_RE.findall(body.group(1)):
        link = _TEAM_LINK_RE.search(tr)
        if link is None:
            continue
        cells = [_text(td) for td in _TD_RE.findall(tr)]
        row = {"team_id": int(link.group(1))}
        if len(cells) >= 11:
            won, drawn, lost = (int(x) for x in cells[4].split("/"))
            row.update(
                played=int(cells[3]),
                won=won,
                drawn=drawn,
                lost=lost,
                points=int(cells[5]),
                goals_for=int(cells[6]),
                goals_against=int(cells[7]),
                rank=int(cells[9]),
            )
        rows.append(row)
    return rows


def _has_teams(m):
    return bool(m.get("team1") and m.get("team2"))


def _is_bye(m):
    return bool(m.get("team1")) != bool(m.get("team2"))


def _played(m):
    return _has_teams(m) and m.get("goals1") is not None and m.get("goals2") is not None


def _classify(stage_matches, league_team_ids, after_swiss):
    """``swiss_round`` / ``final_and_third`` / ``round_robin`` / ``None`` (not a game stage)."""
    games = [m for m in stage_matches if _has_teams(m)]
    if not games:
        return None
    if any((m.get("group_name") or "").strip().lower().startswith("group") for m in stage_matches):
        return "round_robin"
    ids = [m[side]["id"] for m in stage_matches for side in ("team1", "team2") if m.get(side)]
    distinct = set(ids)
    # Only some of the league's teams: a 4-team league's Swiss round looks the same.
    if after_swiss and len(games) == 2 and len(ids) == 4 == len(distinct) < len(league_team_ids):
        return "final_and_third"
    if len(ids) == len(distinct) and distinct <= league_team_ids:
        return "swiss_round"
    return "round_robin"


def _minutes(duration):
    if not duration:
        return None
    h, m, s = (int(x) for x in duration.split(":"))
    return h * 60 + m + (1 if s else 0)


def _ref_key(r):
    return f"{r.get('first_name', '')} {r.get('last_name', '')}".strip()


def _match_record(m, *, round_label=None):
    rec = {
        "number": m["number"],
        "home": str(m["team1"]["id"]) if m.get("team1") else None,
        "away": str(m["team2"]["id"]) if m.get("team2") else None,
        "start": m.get("start"),
        "minutes": _minutes(m.get("duration")),
        "field": (m.get("pitch") or "").strip() or None,
        "referees": [_ref_key(r) for r in m.get("referees") or []],
        "home_goals": m.get("goals1"),
        "away_goals": m.get("goals2"),
        "result_source": "feed" if m.get("goals1") is not None else None,
    }
    if rec["home"] is None and rec["away"] is not None:
        rec["home"], rec["away"] = rec["away"], None
    if round_label:
        rec["label"] = round_label
    return rec


def _standings_rows(rows):
    return [
        {
            "team": str(r["team_id"]),
            **{
                k: r[k]
                for k in (
                    "rank",
                    "played",
                    "won",
                    "drawn",
                    "lost",
                    "points",
                    "goals_for",
                    "goals_against",
                )
            },
        }
        for r in rows
        if "rank" in r
    ]


def _derive_round_results(matches, before, after):
    """Fill missing Swiss-round goals from the cumulative standings delta."""
    if after is None:
        return
    prev = {r["team"]: r for r in before or []}
    now = {r["team"]: r for r in after}
    for m in matches:
        if m["away"] is None or m["home_goals"] is not None:
            continue
        a, b = now.get(m["home"]), now.get(m["away"])
        if a is None or b is None:
            continue
        pa = prev.get(m["home"], {"played": 0, "goals_for": 0, "goals_against": 0})
        pb = prev.get(m["away"], {"played": 0, "goals_for": 0, "goals_against": 0})
        if a["played"] - pa["played"] != 1 or b["played"] - pb["played"] != 1:
            continue
        hg = a["goals_for"] - pa["goals_for"]
        ag = a["goals_against"] - pa["goals_against"]
        if (b["goals_for"] - pb["goals_for"], b["goals_against"] - pb["goals_against"]) != (ag, hg):
            continue
        m.update(home_goals=hg, away_goals=ag, result_source="standings")


def _derive_final_results(matches, table):
    """A final's own table has one match per team: its goals are that match's score."""
    if table is None:
        return
    by_team = {r["team"]: r for r in table}
    for m in matches:
        if m["home_goals"] is not None:
            continue
        a, b = by_team.get(m["home"]), by_team.get(m["away"])
        if (
            a
            and b
            and a["played"] == 1
            and b["played"] == 1
            and a["goals_for"] == b["goals_against"]
        ):
            m.update(
                home_goals=a["goals_for"], away_goals=a["goals_against"], result_source="standings"
            )


def build_replay_input(leagues_payload, matches_payload, standings_pages):
    """``standings_pages``: ``{(league_abbrev, stage_index or None): html}``."""
    feed_matches = matches_payload.get("matches") or []
    teams = OrderedDict()
    for m in sorted(feed_matches, key=lambda m: m["number"]):
        for side in ("team1", "team2"):
            t = m.get(side)
            if t and t["id"] not in teams:
                teams[t["id"]] = t

    leagues_out, out_of_scope = [], []
    field_leagues: dict[str, list[str]] = OrderedDict()
    ref_leagues: dict[str, list[str]] = OrderedDict()
    ref_names: dict[str, tuple[str, str]] = {}

    for league in leagues_payload.get("leagues") or []:
        abbrev, name = league["abbrev"], league["name"]
        lm = [m for m in feed_matches if m.get("league") == name]
        team_ids = {m[s]["id"] for m in lm for s in ("team1", "team2") if m.get(s)}
        if not any(_played(m) for m in lm):
            out_of_scope.append(
                {
                    "league": abbrev,
                    "name": name,
                    "stages": [s["name"] for s in league.get("league_stages") or []],
                    "matches": len(lm),
                    "reason": "no played match between two teams",
                }
            )
            continue

        stages_out = []
        swiss = None
        rr = None
        for index, stage in enumerate(league.get("league_stages") or []):
            sm = sorted(
                (m for m in lm if m.get("league_stage") == stage["name"]),
                key=lambda m: (m.get("start") or "~", m["number"]),
            )
            kind = _classify(sm, team_ids, after_swiss=swiss is not None)
            table = _standings_rows(parse_standings_html(standings_pages.get((abbrev, index), "")))
            state = stage.get("standings_publishing_state")
            if kind == "swiss_round":
                if swiss is None:
                    swiss = {"kind": "swiss", "name": "Swiss", "rounds": []}
                    stages_out.append(swiss)
                    rr = None
                matches = [_match_record(m) for m in sm if _has_teams(m) or _is_bye(m)]
                before = swiss["rounds"][-1]["standings"] if swiss["rounds"] else None
                _derive_round_results(matches, before, table or None)
                swiss["rounds"].append(
                    {
                        "name": stage["name"],
                        "matches": matches,
                        "standings": table or None,
                        "standings_state": state,
                    }
                )
            elif kind == "final_and_third":
                previous = swiss["rounds"][-1]["standings"] if swiss else None
                order = [r["team"] for r in previous or []]
                matches = [_match_record(m) for m in sm if _has_teams(m)]
                matches.sort(
                    key=lambda m: min(
                        order.index(t) if t in order else 99 for t in (m["home"], m["away"])
                    )
                )
                matches[0]["label"], matches[1]["label"] = "F", "3RD"
                _derive_final_results(matches, table or None)
                stages_out.append(
                    {
                        "kind": "final_and_third",
                        "name": stage["name"],
                        "matches": matches,
                        "standings": table or None,
                        "standings_state": state,
                    }
                )
                swiss = rr = None
            elif kind == "round_robin":
                games = [_match_record(m) for m in sm if _has_teams(m)]
                ids = {t for g in games for t in (g["home"], g["away"])}
                if rr is not None and ids == rr["_teams"]:
                    rr["legs"] += 1
                    rr["matches"].extend(games)
                    rr["stage_names"].append(stage["name"])
                    rr["standings"] = table or rr["standings"]
                else:
                    rr = {
                        "kind": "round_robin",
                        "name": stage["name"],
                        "stage_names": [stage["name"]],
                        "legs": 1,
                        "matches": games,
                        "byes_dropped": sum(1 for m in sm if _is_bye(m)),
                        "standings": table or None,
                        "standings_state": state,
                        "_teams": ids,
                    }
                    stages_out.append(rr)
                swiss = None
            for m in sm:
                pitch = (m.get("pitch") or "").strip()
                if pitch and _has_teams(m):
                    field_leagues.setdefault(pitch, [])
                    if abbrev not in field_leagues[pitch]:
                        field_leagues[pitch].append(abbrev)
                for r in m.get("referees") or []:
                    key = _ref_key(r)
                    ref_names[key] = (r.get("first_name", ""), r.get("last_name", ""))
                    ref_leagues.setdefault(key, [])
                    if abbrev not in ref_leagues[key] and _has_teams(m):
                        ref_leagues[key].append(abbrev)
        for st in stages_out:
            st.pop("_teams", None)

        seeding = [
            str(r["team_id"]) for r in parse_standings_html(standings_pages.get((abbrev, None), ""))
        ]
        seeds = _seeds(seeding, stages_out, team_ids)
        leagues_out.append(
            {
                "abbrev": abbrev,
                "name": name,
                "seed_source": "catigoal seeding list"
                if seeding
                else "first-round draw"
                if stages_out and stages_out[0]["kind"] == "swiss"
                else "team id order",
                "teams": [
                    {
                        "key": str(tid),
                        "name": teams[tid]["name"].strip(),
                        "affiliation": (teams[tid].get("affiliation") or "").strip(),
                        "seed": seeds.get(str(tid)),
                    }
                    for tid in sorted(team_ids)
                ],
                "stages": stages_out,
                "final_ranking": _final_ranking(stages_out),
                "final_ranking_outdated": _final_ranking_outdated(stages_out),
            }
        )

    starts = sorted(m["start"] for m in feed_matches if m.get("start"))
    return {
        "format": FORMAT,
        "source": {
            "system": "catigoal",
            "slug": leagues_payload.get("tournament_abbrev"),
            "how": "public REST feed + public standings pages (GET only)",
        },
        "tournament": {
            "name": leagues_payload.get("tournament_name") or "",
            "timezone": matches_payload.get("tournament_publishing_timezone") or "UTC",
            "days": _days(feed_matches),
            "first_start": starts[0] if starts else None,
        },
        "fields": [{"name": k, "leagues": v} for k, v in field_leagues.items()],
        "referees": [
            {
                "key": key,
                "first_name": ref_names[key][0],
                "last_name": ref_names[key][1],
                "leagues": v,
            }
            for key, v in ref_leagues.items()
        ],
        "leagues": leagues_out,
        "out_of_scope": out_of_scope,
    }


def _days(feed_matches):
    """``[{date, starts, ends}]``: the playing window of each day, from the matches."""
    spans: dict[str, list[str]] = {}
    for m in feed_matches:
        if not m.get("start"):
            continue
        date, clock = m["start"][:10], m["start"][11:16]
        minutes = _minutes(m.get("duration")) or 0
        h, mi = int(clock[:2]), int(clock[3:5])
        end = h * 60 + mi + minutes
        spans.setdefault(date, []).extend([clock, f"{end // 60:02d}:{end % 60:02d}"])
    return [{"date": d, "starts": min(v), "ends": max(v)} for d, v in sorted(spans.items())]


def _seeds(seeding, stages, team_ids):
    """Published seeding list, else the order that reproduces CatiGoal's round-1 draw."""
    if seeding:
        return {t: i for i, t in enumerate(seeding, start=1)}
    order: list[str] = []
    bye: list[str] = []
    first = stages[0] if stages else None
    if first and first["kind"] == "swiss":
        for m in sorted(first["rounds"][0]["matches"], key=lambda m: m["number"]):
            if m["away"] is None:
                bye.append(m["home"])
            else:
                order.extend([m["home"], m["away"]])
    order += bye
    order += sorted(str(t) for t in team_ids if str(t) not in order)
    return {t: i for i, t in enumerate(order, start=1)}


def _final_ranking(stages):
    """CatiGoal's final places: a final_and_third table on top of the last Swiss table."""
    ranking: list[dict] = []
    finals = next((s for s in stages if s["kind"] == "final_and_third"), None)
    last = None
    for s in stages:
        if s["kind"] == "swiss" and s["rounds"][-1]["standings"]:
            last = s["rounds"][-1]["standings"]
        elif s["kind"] == "round_robin" and s["standings"]:
            last = s["standings"]
    if finals and finals["standings"]:
        ranking = [{"team": r["team"], "rank": r["rank"]} for r in finals["standings"]]
    placed = {r["team"] for r in ranking}
    if last:
        ranking += [{"team": r["team"], "rank": r["rank"]} for r in last if r["team"] not in placed]
    return ranking or None


def _final_ranking_outdated(stages):
    """True when the table the final ranking comes from was published before later changes."""
    tables = []
    for s in stages:
        if s["kind"] == "swiss":
            tables.append(s["rounds"][-1])
        elif s["standings"]:
            tables.append(s)
    finals = [s for s in stages if s["kind"] == "final_and_third"]
    used = finals[-1:] + tables[-1:] if finals else tables[-1:]
    return any(t.get("standings_state") == "PUBLISHED_OUTDATED" for t in used if t)


def anonymise(data):
    """Replace every name and CatiGoal id; keep structure, order, times, scores.

    Teams become ``Team <league>-<nn>`` (numbered by CatiGoal id order, so the scoreboard's
    id fallback sees the same order), affiliations ``Organization <n>``, referees
    ``Referee <n>``, fields keep their CatiGoal names (``A_Field01``...), which are not
    personal. The tournament is renamed.
    """
    team_map, org_map, ref_map = {}, OrderedDict(), OrderedDict()
    for league in data["leagues"]:
        for i, team in enumerate(sorted(league["teams"], key=lambda t: int(t["key"])), start=1):
            team_map[team["key"]] = (
                f"T{len(team_map) + 1:03d}",
                f"Team {league['abbrev']}-{i:02d}",
            )
            org = team.get("affiliation") or ""
            if org and org not in org_map:
                org_map[org] = f"Organization {len(org_map) + 1}"
    # Numbered in (last name, first name) order: auto-place breaks referee ties by name,
    # so the anonymised replay must sort them the same way to place matches the same way.
    by_name = sorted(
        enumerate(data["referees"]), key=lambda ir: (ir[1]["last_name"], ir[1]["first_name"], ir[0])
    )
    for rank, (_i, ref) in enumerate(by_name, start=1):
        ref_map[ref["key"]] = f"R{rank:02d}"

    def tkey(k):
        return team_map[k][0] if k is not None else None

    def rkey(k):
        return ref_map.get(k, k)

    out = {
        **data,
        "source": {**data["source"], "anonymised": True},
        "tournament": {**data["tournament"], "name": "Replayed open (anonymised)"},
        "referees": [
            {
                "key": ref_map[r["key"]],
                "first_name": "Referee",
                "last_name": ref_map[r["key"]][1:],  # "01".."NN": same order as the real names
                "leagues": r["leagues"],
            }
            for r in data["referees"]
        ],
        "leagues": [],
        # League names of non-game entries can name people ("<name> Recap"): keep codes only.
        "out_of_scope": [{**o, "name": o["league"]} for o in data["out_of_scope"]],
    }

    def match(m):
        return {
            **m,
            "home": tkey(m["home"]),
            "away": tkey(m["away"]),
            "referees": [rkey(r) for r in m["referees"]],
        }

    def table(rows):
        return None if rows is None else [{**r, "team": tkey(r["team"])} for r in rows]

    for league in data["leagues"]:
        stages = []
        for s in league["stages"]:
            s = dict(s)
            if s["kind"] == "swiss":
                s["rounds"] = [
                    {
                        **r,
                        "matches": [match(m) for m in r["matches"]],
                        "standings": table(r["standings"]),
                    }
                    for r in s["rounds"]
                ]
            else:
                s["matches"] = [match(m) for m in s["matches"]]
                s["standings"] = table(s["standings"])
            stages.append(s)
        out["leagues"].append(
            {
                **league,
                "teams": [
                    {
                        "key": tkey(t["key"]),
                        "name": team_map[t["key"]][1],
                        "affiliation": org_map.get(t.get("affiliation") or "", ""),
                        "seed": t["seed"],
                    }
                    for t in league["teams"]
                ],
                "stages": stages,
                "final_ranking": table(league["final_ranking"]),
            }
        )
    return out


def summarise(data):
    """Counts and formats, one line each, for the export summary."""
    lines = [
        f"{data['source'].get('slug')}: {len(data['leagues'])} replayable league(s), "
        f"{len(data['fields'])} field(s), {len(data['referees'])} referee(s), "
        f"days {', '.join(d['date'] for d in data['tournament']['days'])}"
    ]
    for league in data["leagues"]:
        parts = []
        for s in league["stages"]:
            if s["kind"] == "swiss":
                n = sum(1 for r in s["rounds"] for m in r["matches"] if m["away"] is None)
                derived = sum(
                    1
                    for r in s["rounds"]
                    for m in r["matches"]
                    if m.get("result_source") == "standings"
                )
                parts.append(
                    f"Swiss x{len(s['rounds'])} rounds ({n} byes, {derived} results from standings)"
                )
            elif s["kind"] == "final_and_third":
                parts.append("final + third-place match (top 4, no semis)")
            else:
                parts.append(f"round robin x{s['legs']} leg(s), {len(s['matches'])} matches")
        lines.append(
            f"  {league['abbrev']}: {len(league['teams'])} teams; {'; '.join(parts)}; "
            f"seeds from {league['seed_source']}"
        )
    for o in data["out_of_scope"]:
        lines.append(f"  out of scope {o['league']} ({o['matches']} rows): {o['reason']}")
    counts = Counter(
        m.get("result_source")
        for league in data["leagues"]
        for s in league["stages"]
        for m in (
            [m for r in s["rounds"] for m in r["matches"]] if s["kind"] == "swiss" else s["matches"]
        )
        if m["away"] is not None
    )
    lines.append(f"  results: {dict(counts)}")
    return lines
