"""Pure planner: turn a FeedDTO + ImportParams + ExistingSnapshot into a Plan.

This file is built up across several tasks:
  - plan_stages()  : collapse the leagues-endpoint stage list into Stages
  - (Task 9) team/country planning
  - (Task 10) match mapping
  - (Task 11) build_plan() orchestration + create/update/skip + warnings
"""

import contextlib
import datetime
from collections import defaultdict

from .country import resolve_country
from .plan import (
    Action,
    ImportWarning,
    Plan,
    PlannedLeague,
    PlannedMatch,
    PlannedReferee,
    PlannedStage,
    PlannedStageEntry,
    PlannedTeam,
    PlannedTournament,
    PlannedVenue,
)
from .stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SWISS,
    UNKNOWN,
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
                # Per-round source stages ("SwissR1".."SwissRN") carry their
                # round number; a single bare "Swiss" stage carries None. When
                # the rounds are unknown, seed a one-round shell so the stage is
                # valid (Swiss matches require a stage_round) and the host can
                # extend it — a later feed that splits rounds adds them on
                # re-import.
                numbered = sorted(r for _, _, r in run["members"] if r is not None)
                if numbered:
                    swiss_rounds, round_indexes = max(numbered), numbered
                else:
                    swiss_rounds, round_indexes = 1, [1]
                plan.append(
                    PlannedStage(
                        action=Action.CREATE,
                        league_abbrev=lg.abbrev,
                        name="Swiss",
                        stage_type=SWISS,
                        order=first_pos,
                        swiss_rounds=swiss_rounds,
                        stage_round_indexes=round_indexes,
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


def _points_for(home_goals, away_goals, params):
    """Recompute (home_points, away_points) from goals + the host points scheme.

    Mirrors ``Match.auto_points_for`` but reads the scheme off ImportParams (the
    planner is pure and has no Tournament). Design §3 is explicit: CatiGoal
    standings stats are not imported — points are derived locally."""
    if home_goals > away_goals:
        return params.points_win, params.points_loss
    if home_goals < away_goals:
        return params.points_loss, params.points_win
    return params.points_draw, params.points_draw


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

        # Import the upstream result (status=completed) only when the host opted
        # in AND the feed actually carries a score. A tied score in a single-elim
        # stage can't be a completed match (the model forbids a tied knockout —
        # _record_completed_errors), so fall back to a scheduled fixture and flag
        # it rather than plan a row the committer/DB would reject.
        if params.import_scores and already:
            if stage.stage_type == SINGLE_ELIM and m.goals1 == m.goals2:
                matches.append(
                    PlannedMatch(
                        home_team_cid=m.team1_id,
                        away_team_cid=m.team2_id,
                        is_bye=False,
                        status="scheduled",
                        already_scored=True,
                        **base,
                    )
                )
                warnings.append(
                    (
                        "score_not_imported",
                        f"Match {m.number} is a tied single-elim result "
                        f"({m.goals1}:{m.goals2}); a knockout cannot end level, "
                        f"so it was imported as a scheduled fixture to score here.",
                    )
                )
                continue
            hp, ap = _points_for(m.goals1, m.goals2, params)
            matches.append(
                PlannedMatch(
                    home_team_cid=m.team1_id,
                    away_team_cid=m.team2_id,
                    is_bye=False,
                    status="completed",
                    already_scored=True,
                    home_goals=m.goals1,
                    away_goals=m.goals2,
                    home_points=hp,
                    away_points=ap,
                    **base,
                )
            )
            continue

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


def _date_range(feed):
    dates = []
    for m in feed.matches:
        if m.start:
            with contextlib.suppress(ValueError):
                dates.append(datetime.date.fromisoformat(m.start[:10]))
    if not dates:
        today = datetime.date.today()
        return today, today
    return min(dates), max(dates)


def _short_name(pitch):
    return pitch[:20]


def build_plan(feed, params, snapshot):
    plan = Plan()

    # ---- tournament ----
    tz = params.timezone or feed.meta.timezone or "UTC"
    tour_action = Action.UPDATE if snapshot.tournament is not None else Action.CREATE
    plan.tournament = PlannedTournament(
        action=tour_action,
        name=feed.meta.name,
        slug=feed.meta.slug.lower(),
        timezone=tz,
        header_type=feed.meta.header_type,
        source_url=feed.meta.source_url,
    )
    plan.tournament_start_date, plan.tournament_end_date = _date_range(feed)
    if params.start_date:
        plan.tournament_start_date = params.start_date
    if params.end_date:
        plan.tournament_end_date = params.end_date
    if not params.timezone and not feed.meta.timezone:
        # tz fell back to UTC: naive feed start times would be read as UTC and
        # the whole schedule shifts by the host country's offset. Flag it so
        # the command/web layer can require an explicit override.
        plan.warnings.append(
            ImportWarning(
                kind="timezone_missing",
                message=(
                    f"CatiGoal published no timezone for {feed.meta.slug!r}; "
                    f"defaulted to UTC. Supply a timezone to schedule correctly."
                ),
            )
        )
    elif params.timezone and feed.meta.timezone and params.timezone != feed.meta.timezone:
        # The host overrode the feed's timezone with a different one. Feed start
        # times are naive wall-clock; reading them in a zone other than the one
        # CatiGoal published shifts every fixture. Surface it for confirmation
        # rather than silently applying the override (issue #105).
        plan.warnings.append(
            ImportWarning(
                kind="timezone_mismatch",
                message=(
                    f"Selected timezone {params.timezone!r} differs from CatiGoal's "
                    f"published {feed.meta.timezone!r}; match times will be read as "
                    f"{params.timezone!r}. Clear the override to use CatiGoal's."
                ),
            )
        )

    # ---- stages (competitive only; non-competitive omitted) ----
    plan.stages = plan_stages(feed)
    for s in plan.stages:
        if (s.league_abbrev, s.name) in snapshot.stage_pk_by_key:
            s.action = Action.SKIP
    competitive = {s.league_abbrev for s in plan.stages}

    # ---- leagues (only those with >=1 competitive stage, in feed order) ----
    order = 0
    for lg in feed.leagues:
        if lg.abbrev not in competitive:
            continue
        order += 1
        action = Action.SKIP if lg.abbrev in snapshot.league_pk_by_abbrev else Action.CREATE
        plan.leagues.append(
            PlannedLeague(action=action, abbrev=lg.abbrev, name=lg.name, order=order)
        )

    # ---- teams (only those in a competitive league) ----
    for t in plan_teams(feed, params):
        if t.league_abbrev not in competitive:
            continue
        if t.catigoal_id in snapshot.team_pk_by_cid:
            t.action = Action.SKIP
        plan.teams.append(t)
        if t.country_flagged:
            plan.warnings.append(
                ImportWarning(
                    kind="country_unresolved",
                    message=f"Team {t.name!r} ({t.affiliation_raw!r}) has no "
                    f"resolvable country; defaulted to "
                    f"{params.default_country or '(unset)'}.",
                )
            )

    # ---- venues ----
    pitches = sorted(
        {m.pitch for m in feed.matches if m.pitch and not m.pitch.lower().startswith("interview")}
    )
    for p in pitches:
        action = Action.SKIP if p in snapshot.venue_pk_by_name else Action.CREATE
        plan.venues.append(PlannedVenue(action=action, name=p, short_name=_short_name(p)))

    # ---- matches ----
    matches, dropped, mwarnings = plan_matches(feed, plan.stages, params)
    for num in dropped:
        plan.warnings.append(
            ImportWarning(
                kind="placeholder_dropped",
                message=f"Match {num} has no teams assigned (empty bracket slot); dropped.",
            )
        )
    for kind, msg in mwarnings:
        plan.warnings.append(ImportWarning(kind=kind, message=msg))
    for m in matches:
        prev = snapshot.match_lastpub_by_seq.get(m.sequence)
        if prev is None:
            continue  # not present locally -> CREATE (the dataclass default)
        if prev != m.last_published:
            m.action = Action.UPDATE
        elif (
            params.import_scores
            and m.status == "completed"
            and not m.is_bye
            and snapshot.match_status_by_seq.get(m.sequence) == "scheduled"
        ):
            # Feed unchanged, but the host has now opted into scores and this
            # still-unplayed local fixture has an upstream result to apply. A
            # result already played here is no longer 'scheduled', so it stays
            # SKIP and is never overwritten.
            m.action = Action.UPDATE
        else:
            m.action = Action.SKIP
    plan.matches = matches

    # ---- stage entries (distinct teams per stage from its matches) ----
    # Carry the match's group onto the entry so imported multi-group
    # round-robin stages render per-group standings (run_state/standings read
    # StageEntry.group). A team's matches in a group share that group number.
    seen = set()
    for m in matches:
        for cid in (m.home_team_cid, m.away_team_cid):
            if cid is not None and (m.stage_key, cid) not in seen:
                seen.add((m.stage_key, cid))
                plan.stage_entries.append(
                    PlannedStageEntry(stage_key=m.stage_key, catigoal_team_id=cid, group=m.group)
                )

    # ---- referees (distinct by name) ----
    refnames = set()
    for m in feed.matches:
        refnames.update(m.referees)
    for first, last in sorted(refnames):
        plan.referees.append(PlannedReferee(action=Action.CREATE, first_name=first, last_name=last))

    # ---- UNKNOWN-stage warnings ----
    known_pairs = {(s.league_abbrev, raw) for s in plan.stages for raw in s.source_stages}
    for lg in feed.leagues:
        for raw in lg.stage_names:
            kind, _ = classify_stage(raw)
            if kind == UNKNOWN and (lg.abbrev, raw) not in known_pairs:
                plan.warnings.append(
                    ImportWarning(
                        kind="unknown_stage",
                        message=f"League {lg.abbrev}: stage {raw!r} did not classify; "
                        f"its matches were NOT imported.",
                    )
                )
    return plan
