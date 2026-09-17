"""Pure planner: FeedDTO + ImportParams + ExistingSnapshot -> Plan (no DB access)."""

import contextlib
import datetime
from collections import defaultdict

from .country import resolve_country
from .plan import (
    Action,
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
from .stages import ROUND_ROBIN, SINGLE_ELIM, SWISS, UNKNOWN, classify_stage, group_name_to_int

_RR_ROUNDS = "rr_rounds"  # numbered "Groupphase N" run, collapsed into one RR stage


def _runs(stage_names):
    """Group a league's feed stage names into runs: consecutive Swiss rounds and
    consecutive numbered group phases collapse; everything else is a run of one."""
    runs = []
    for pos, raw in enumerate(stage_names):
        kind, rnd = classify_stage(raw)
        if kind == ROUND_ROBIN and rnd is not None:
            kind = _RR_ROUNDS
        if kind in (SWISS, _RR_ROUNDS) and runs and runs[-1][0] == kind:
            runs[-1][1].append((pos, raw, rnd))
        else:
            runs.append((kind, [(pos, raw, rnd)]))
    return runs


def plan_stages(feed):
    """PlannedStages with gap-free per-league order; SKIP/UNKNOWN stages are omitted
    (build_plan re-derives UNKNOWN ones as warnings)."""
    by_pair = defaultdict(list)
    for m in feed.matches:
        by_pair[(m.league_name, m.league_stage)].append(m)

    out = []
    for lg in feed.leagues:
        planned = []
        for kind, members in _runs(lg.stage_names):
            raws = [raw for _, raw, _ in members]
            common = dict(
                action=Action.CREATE,
                league_abbrev=lg.abbrev,
                order=members[0][0],
                source_stages=raws,
            )
            if kind == SWISS:
                rounds = sorted(r for _, _, r in members)
                planned.append(
                    PlannedStage(
                        name="Swiss",
                        stage_type=SWISS,
                        swiss_rounds=max(rounds),
                        stage_round_indexes=rounds,
                        **common,
                    )
                )
            elif kind == _RR_ROUNDS:
                planned.append(
                    PlannedStage(
                        name="Group Phase",
                        stage_type=ROUND_ROBIN,
                        rr_legs=1,
                        n_groups=1,
                        stage_round_indexes=sorted(r for _, _, r in members),
                        **common,
                    )
                )
            elif kind == ROUND_ROBIN:
                groups = {
                    g
                    for g in (group_name_to_int(m.group_name) for m in by_pair[(lg.name, raws[0])])
                    if g is not None
                }
                planned.append(
                    PlannedStage(
                        name=raws[0],
                        stage_type=ROUND_ROBIN,
                        rr_legs=1,
                        n_groups=len(groups) or 1,
                        **common,
                    )
                )
            elif kind == SINGLE_ELIM:
                planned.append(
                    PlannedStage(name=raws[0], stage_type=SINGLE_ELIM, se_bracket_size=2, **common)
                )
        planned.sort(key=lambda s: s.order)
        for i, s in enumerate(planned, 1):
            s.order = i
        out.extend(planned)
    return out


def _points_for(home_goals, away_goals, params):
    """Points from the host scheme; CatiGoal's own standings stats are never imported."""
    if home_goals > away_goals:
        return params.points_win, params.points_loss
    if home_goals < away_goals:
        return params.points_loss, params.points_win
    return params.points_draw, params.points_draw


def plan_teams(feed, params):
    """One PlannedTeam per distinct CatiGoal team id; unresolved countries get the
    host default and are flagged."""
    league_abbrev = {lg.name: lg.abbrev for lg in feed.leagues}
    out = []
    for cid, t in sorted(feed.teams.items()):
        code = resolve_country(t.affiliation)
        out.append(
            PlannedTeam(
                action=Action.CREATE,
                catigoal_id=cid,
                name=t.name,
                league_abbrev=league_abbrev.get(t.league_name, t.league_name),
                country=code or params.default_country,
                country_flagged=code is None,
                affiliation_raw=t.affiliation,
            )
        )
    return out


def _stage_index(stages):
    """(league_abbrev, raw feed stage) -> (PlannedStage, round_idx); the i-th source
    stage of a collapsed run maps to its i-th round."""
    idx = {}
    for s in stages:
        for pos, raw in enumerate(s.source_stages):
            rnd = s.stage_round_indexes[pos] if s.stage_round_indexes else None
            idx[(s.league_abbrev, raw)] = (s, rnd)
    return idx


def plan_matches(feed, stages, params):
    """Return (matches, dropped_numbers, [(warning_kind, message)]). Matches in
    skip/unknown stages and both-null bracket placeholders are excluded."""
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    idx = _stage_index(stages)
    matches, dropped, warnings = [], [], []

    for m in feed.matches:
        abbrev = abbrev_of.get(m.league_name, m.league_name)
        entry = idx.get((abbrev, m.league_stage))
        if entry is None:
            continue
        stage, rnd = entry
        if m.team1_id is None and m.team2_id is None:
            dropped.append(m.number)
            continue

        base = dict(
            action=Action.CREATE,
            league_abbrev=abbrev,
            stage_key=stage.key,
            sequence=m.number,
            home_team_cid=m.team1_id,
            away_team_cid=m.team2_id,
            scheduled_start=m.start,
            duration=m.duration,
            venue_name=m.pitch,
            last_published=m.last_published,
            stage_round_index=rnd if stage.stage_type == SWISS else None,
            group=group_name_to_int(m.group_name),
            referees=m.referees,
        )
        if m.team2_id is None:
            matches.append(
                PlannedMatch(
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

        scored = m.goals1 is not None and m.goals2 is not None
        result = dict(status="scheduled")
        if params.import_scores and scored:
            if stage.stage_type == SINGLE_ELIM and m.goals1 == m.goals2:
                # The model forbids a tied knockout; import as a fixture to score here.
                warnings.append(
                    (
                        "score_not_imported",
                        f"Match {m.number} is a tied single-elim result "
                        f"({m.goals1}:{m.goals2}); a knockout cannot end level, "
                        f"so it was imported as a scheduled fixture to score here.",
                    )
                )
            else:
                hp, ap = _points_for(m.goals1, m.goals2, params)
                result = dict(
                    status="completed",
                    home_goals=m.goals1,
                    away_goals=m.goals2,
                    home_points=hp,
                    away_points=ap,
                )
        elif scored:
            warnings.append(
                (
                    "already_scored",
                    f"Match {m.number} already has a score on CatiGoal; "
                    f"imported as scheduled (this app owns the result).",
                )
            )
        matches.append(PlannedMatch(is_bye=False, already_scored=scored, **base, **result))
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


def build_plan(feed, params, snapshot):
    plan = Plan()
    tz = params.timezone or feed.meta.timezone or "UTC"
    plan.tournament = PlannedTournament(
        action=Action.UPDATE if snapshot.tournament is not None else Action.CREATE,
        name=feed.meta.name,
        slug=feed.meta.slug.lower(),
        timezone=tz,
        header_type=feed.meta.header_type,
        source_url=feed.meta.source_url,
    )
    start, end = _date_range(feed)
    plan.tournament_start_date = params.start_date or start
    plan.tournament_end_date = params.end_date or end
    # Feed start times are naive wall-clock: reading them in the wrong zone
    # shifts the whole schedule, so both fallback and override are surfaced.
    if not params.timezone and not feed.meta.timezone:
        plan.warn(
            "timezone_missing",
            f"CatiGoal published no timezone for {feed.meta.slug!r}; "
            f"defaulted to UTC. Supply a timezone to schedule correctly.",
        )
    elif params.timezone and feed.meta.timezone and params.timezone != feed.meta.timezone:
        plan.warn(
            "timezone_mismatch",
            f"Selected timezone {params.timezone!r} differs from CatiGoal's "
            f"published {feed.meta.timezone!r}; match times will be read as "
            f"{params.timezone!r}. Clear the override to use CatiGoal's.",
        )

    plan.stages = plan_stages(feed)
    for s in plan.stages:
        if s.key in snapshot.stage_pk_by_key:
            s.action = Action.SKIP
    competitive = {s.league_abbrev for s in plan.stages}

    for lg in (lg for lg in feed.leagues if lg.abbrev in competitive):
        action = Action.SKIP if lg.abbrev in snapshot.league_pk_by_abbrev else Action.CREATE
        plan.leagues.append(
            PlannedLeague(
                action=action, abbrev=lg.abbrev, name=lg.name, order=len(plan.leagues) + 1
            )
        )

    for t in plan_teams(feed, params):
        if t.league_abbrev not in competitive:
            continue
        if t.catigoal_id in snapshot.team_pk_by_cid:
            t.action = Action.SKIP
        plan.teams.append(t)
        if t.country_flagged:
            plan.warn(
                "country_unresolved",
                f"Team {t.name!r} ({t.affiliation_raw!r}) has no resolvable country; "
                f"defaulted to {params.default_country or '(unset)'}.",
            )

    pitches = {
        m.pitch for m in feed.matches if m.pitch and not m.pitch.lower().startswith("interview")
    }
    for p in sorted(pitches):
        action = Action.SKIP if p in snapshot.venue_pk_by_name else Action.CREATE
        plan.venues.append(PlannedVenue(action=action, name=p, short_name=p[:20]))

    matches, dropped, mwarnings = plan_matches(feed, plan.stages, params)
    for num in dropped:
        plan.warn(
            "placeholder_dropped",
            f"Match {num} has no teams assigned (empty bracket slot); dropped.",
        )
    for kind, msg in mwarnings:
        plan.warn(kind, msg)
    for m in matches:
        prev = snapshot.match_lastpub_by_seq.get(m.sequence)
        if prev is None:
            continue  # not present locally -> CREATE
        # An unchanged feed row still updates when the host has now opted into
        # scores and the local fixture is unplayed; a result played here stays SKIP.
        if prev != m.last_published or (
            params.import_scores
            and m.status == "completed"
            and not m.is_bye
            and snapshot.match_status_by_seq.get(m.sequence) == "scheduled"
        ):
            m.action = Action.UPDATE
        else:
            m.action = Action.SKIP
    plan.matches = matches

    # Entries carry the match group so multi-group RR stages get per-group standings.
    seen = set()
    for m in matches:
        for cid in (m.home_team_cid, m.away_team_cid):
            if cid is not None and (m.stage_key, cid) not in seen:
                seen.add((m.stage_key, cid))
                plan.stage_entries.append(
                    PlannedStageEntry(stage_key=m.stage_key, catigoal_team_id=cid, group=m.group)
                )

    refnames = {name for m in feed.matches for name in m.referees}
    for first, last in sorted(refnames):
        plan.referees.append(PlannedReferee(action=Action.CREATE, first_name=first, last_name=last))

    known_pairs = {(s.league_abbrev, raw) for s in plan.stages for raw in s.source_stages}
    for lg in feed.leagues:
        for raw in lg.stage_names:
            if classify_stage(raw)[0] == UNKNOWN and (lg.abbrev, raw) not in known_pairs:
                plan.warn(
                    "unknown_stage",
                    f"League {lg.abbrev}: stage {raw!r} did not classify; "
                    f"its matches were NOT imported.",
                )
    return plan
