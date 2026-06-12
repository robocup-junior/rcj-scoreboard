"""Pure planner: turn a FeedDTO + ImportParams + ExistingSnapshot into a Plan.

This file is built up across several tasks:
  - plan_stages()  : collapse the leagues-endpoint stage list into Stages
  - (Task 9) team/country planning
  - (Task 10) match mapping
  - (Task 11) build_plan() orchestration + create/update/skip + warnings
"""

from collections import defaultdict

from .country import resolve_country
from .plan import Action, PlannedMatch, PlannedStage, PlannedTeam
from .stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SWISS,
    classify_stage,
)


def _matches_by_pair(feed):
    by_pair = defaultdict(list)
    for m in feed.matches:
        by_pair[(m.league_name, m.league_stage)].append(m)
    return by_pair


def plan_stages(feed):
    """Return a list[PlannedStage] (skip/unknown stages omitted), with
    gap-free order per league. Collapses Swiss runs and numbered-groupphase
    runs. UNKNOWN stages are dropped here; build_plan() re-derives them as
    warnings (Task 11)."""
    by_pair = _matches_by_pair(feed)
    out = []

    for lg in feed.leagues:
        names = list(lg.stage_names)
        runs = []  # each: {kind, members:[(pos, raw, round_idx)]}
        swiss_run = gp_run = None
        for pos, raw in enumerate(names):
            kind, rnd = classify_stage(raw)
            if kind == SWISS:
                if swiss_run is None:
                    swiss_run = {"kind": SWISS, "members": []}
                    runs.append(swiss_run)
                swiss_run["members"].append((pos, raw, rnd))
                continue
            swiss_run = None
            if kind == ROUND_ROBIN and rnd is not None:  # numbered groupphase
                if gp_run is None:
                    gp_run = {"kind": "RR_ROUNDS", "members": []}
                    runs.append(gp_run)
                gp_run["members"].append((pos, raw, rnd))
                continue
            gp_run = None
            runs.append({"kind": kind, "members": [(pos, raw, rnd)]})

        plan = []
        for run in runs:
            kind = run["kind"]
            first_pos = run["members"][0][0]
            raws = [mem[1] for mem in run["members"]]

            if kind == SWISS:
                rounds = sorted(r for _, _, r in run["members"])
                plan.append(
                    PlannedStage(
                        action=Action.CREATE,
                        league_abbrev=lg.abbrev,
                        name="Swiss",
                        stage_type=SWISS,
                        order=first_pos,
                        swiss_rounds=max(rounds),
                        stage_round_indexes=rounds,
                        source_stages=raws,
                    )
                )
            elif kind == "RR_ROUNDS":
                rounds = sorted(r for _, _, r in run["members"])
                plan.append(
                    PlannedStage(
                        action=Action.CREATE,
                        league_abbrev=lg.abbrev,
                        name="Group Phase",
                        stage_type=ROUND_ROBIN,
                        order=first_pos,
                        rr_legs=1,
                        n_groups=1,
                        stage_round_indexes=rounds,
                        source_stages=raws,
                    )
                )
            elif kind in (ROUND_ROBIN, SINGLE_ELIM):
                raw = raws[0]
                ms = by_pair.get((lg.name, raw), [])
                ps = PlannedStage(
                    action=Action.CREATE,
                    league_abbrev=lg.abbrev,
                    name=raw,
                    stage_type=kind,
                    order=first_pos,
                    source_stages=[raw],
                )
                if kind == ROUND_ROBIN:
                    ps.rr_legs = 1
                    groups = {gi for gi in (_group_int(m.group_name) for m in ms) if gi is not None}
                    ps.n_groups = len(groups) or 1
                else:
                    ps.se_bracket_size = 2
                plan.append(ps)
            # SKIP / UNKNOWN: omitted from the stage list

        plan.sort(key=lambda s: s.order)
        for i, s in enumerate(plan, 1):
            s.order = i
        out.extend(plan)
    return out


def _group_int(group_name):
    from .stages import group_name_to_int

    return group_name_to_int(group_name)


def plan_teams(feed, params):
    """One PlannedTeam per distinct catigoal team id. Resolves country;
    unresolved -> host default + country_flagged=True."""
    league_abbrev = {lg.name: lg.abbrev for lg in feed.leagues}
    out = []
    for cid, t in sorted(feed.teams.items()):
        code = resolve_country(t.affiliation)
        flagged = code is None
        out.append(
            PlannedTeam(
                action=Action.CREATE,
                catigoal_id=cid,
                name=t.name,
                league_abbrev=league_abbrev.get(t.league_name, t.league_name),
                country=code or params.default_country,
                country_flagged=flagged,
                affiliation_raw=t.affiliation,
            )
        )
    return out


def _stage_index(stages):
    """Map each source league_stage (league_abbrev, raw) -> (PlannedStage, round_idx).
    For swiss/numbered-RR the i-th listed source stage maps to the i-th round."""
    idx = {}
    for s in stages:
        for pos, raw in enumerate(s.source_stages, start=1):
            rnd = s.stage_round_indexes[pos - 1] if s.stage_round_indexes else None
            idx[(s.league_abbrev, raw)] = (s, rnd)
    return idx


def plan_matches(feed, stages, params):
    """Map feed matches to PlannedMatch (scheduled fixtures). Returns
    (matches, dropped_numbers, warnings). Matches in skip/unknown stages and
    both-null placeholders are excluded."""
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    idx = _stage_index(stages)
    matches, dropped, warnings = [], [], []

    for m in feed.matches:
        abbrev = abbrev_of.get(m.league_name, m.league_name)
        entry = idx.get((abbrev, m.league_stage))
        if entry is None:
            continue  # skip/unknown/non-competitive stage
        stage, rnd = entry

        if m.team1_id is None and m.team2_id is None:
            dropped.append(m.number)  # empty bracket placeholder
            continue

        base = dict(
            action=Action.CREATE,
            league_abbrev=abbrev,
            stage_key=stage.key,
            sequence=m.number,
            scheduled_start=m.start,
            duration=m.duration,
            venue_name=m.pitch,
            last_published=m.last_published,
            stage_round_index=rnd if stage.stage_type == SWISS else None,
            group=_group_int(m.group_name),
        )

        if m.team2_id is None:  # bye (team1 set, team2 null)
            matches.append(
                PlannedMatch(
                    home_team_cid=m.team1_id,
                    away_team_cid=None,
                    is_bye=True,
                    status="completed",
                    home_goals=10,
                    away_goals=0,
                    home_points=params.points_win,
                    away_points=0,
                    **base,
                )
            )
            continue

        already = m.goals1 is not None and m.goals2 is not None
        matches.append(
            PlannedMatch(
                home_team_cid=m.team1_id,
                away_team_cid=m.team2_id,
                is_bye=False,
                status="scheduled",
                already_scored=already,
                **base,
            )
        )
        if already:
            warnings.append(
                (
                    "already_scored",
                    f"Match {m.number} already has a score on CatiGoal; "
                    f"imported as scheduled (this app owns the result).",
                )
            )
    return matches, dropped, warnings
