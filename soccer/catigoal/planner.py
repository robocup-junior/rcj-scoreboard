"""Pure planner: FeedDTO + ImportParams + ExistingSnapshot -> Plan (no DB access)."""

import datetime
import functools
import re
from collections import defaultdict

from django_countries import Countries

from core.affiliation import name_key
from soccer.catigoal.plan import (
    FIELD_NOT_USABLE,
    Action,
    Plan,
    PlannedEvent,
    PlannedField,
    PlannedLeague,
    PlannedMatch,
    PlannedReferee,
    PlannedStage,
    PlannedStageEntry,
    PlannedTeam,
    PlannedTournament,
)
from soccer.catigoal.stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SWISS,
    UNKNOWN,
    classify_stage,
    final_set,
    group_name_to_int,
    is_interview,
)

_ALIASES_BY_CODE = {
    "KR": ("republic of korea", "korea", "south korea"),
    "TW": ("chinese taipei", "taiwan"),
    "IR": ("iran",),
    "RU": ("russia",),
    "GB": ("uk", "united kingdom"),
    "US": ("usa", "united states", "united states of america"),
    "AE": ("uae", "united arab emirates"),
    "BR": ("brasil",),
    "MO": ("macau", "macao"),
    "HK": ("hong kong",),
    "VN": ("vietnam",),
    "CZ": ("czech republic", "czechia"),
}
_ALIAS = {name: code for code, names in _ALIASES_BY_CODE.items() for name in names}

_SEP = re.compile(r"\s*-\s*")


@functools.lru_cache(maxsize=1)
def _name_map():
    return {**{str(name).casefold(): code for code, name in Countries()}, **_ALIAS}


@functools.lru_cache(maxsize=1)
def _scan_pairs():
    """Longest name first; names under 4 chars ('uk', 'usa') only match as whole segments."""
    return sorted(
        ((n, c) for n, c in _name_map().items() if len(n) >= 4), key=lambda kv: -len(kv[0])
    )


def resolve_country(affiliation):
    """The ISO-3166 alpha-2 code of a free-text ``affiliation``, or None.

    Each ``-``-separated segment is tried as an exact country name, then a longest-match
    substring scan runs over the whole string.
    """
    if not affiliation or not affiliation.strip():
        return None
    names = _name_map()
    for seg in _SEP.split(affiliation):
        code = names.get(seg.strip().casefold())
        if code:
            return code
    hay = re.sub(r"\s+", " ", affiliation).casefold()
    for name, code in _scan_pairs():
        if name in hay:
            return code
    return None


_RR_ROUNDS = "rr_rounds"  # numbered "Groupphase N" run, collapsed into one RR stage


def _runs(stage_names):
    """Collapse consecutive Swiss rounds and numbered group phases; others run alone."""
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
    """PlannedStages with gap-free per-league order; SKIP/UNKNOWN stages are omitted."""
    out = []
    for lg in feed.leagues:
        planned = []
        for kind, members in _runs(lg.stage_names):
            raws = [raw for _, raw, _ in members]
            rounds = sorted(rnd for _, _, rnd in members if rnd is not None)
            if kind == SWISS:
                # A bare "Swiss" stage has no round numbers: seed a one-round shell
                # (Swiss matches need a stage_round) that the host can extend.
                shape = dict(
                    name="Swiss",
                    swiss_rounds=max(rounds, default=1),
                    stage_round_indexes=rounds or [1],
                )
            elif kind == _RR_ROUNDS:
                kind = ROUND_ROBIN
                shape = dict(name="Group Phase", rr_legs=1, stage_round_indexes=rounds)
            elif kind == ROUND_ROBIN:
                shape = dict(name=raws[0], rr_legs=1)
            elif kind == SINGLE_ELIM:
                shape = dict(name=raws[0], se_bracket_size=2)
            else:
                continue
            planned.append(
                PlannedStage(
                    action=Action.CREATE,
                    league_abbrev=lg.abbrev,
                    stage_type=kind,
                    order=len(planned) + 1,
                    source_stages=raws,
                    **shape,
                )
            )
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
    """One PlannedTeam per CatiGoal id; unresolved countries get the default and a flag."""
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
                country=code or params.default_country or "",
                country_flagged=code is None,
                affiliation_raw=t.affiliation,
            )
        )
    return out


def _stage_index(stages):
    """(league_abbrev, raw feed stage) -> (PlannedStage, i-th round of a collapsed run)."""
    idx = {}
    for s in stages:
        for pos, raw in enumerate(s.source_stages):
            rnd = s.stage_round_indexes[pos] if s.stage_round_indexes else None
            idx[(s.league_abbrev, raw)] = (s, rnd)
    return idx


def _is_bye(m, stage_type):
    """The feed has no word for a bye: it is a match with one team. In a knockout such a match
    without a score is one whose other team is not known yet."""
    if m.team1_id is None or m.team2_id is not None:
        return False
    return stage_type != SINGLE_ELIM or m.goals1 is not None


def _round_labels(feed):
    """``{match number: "F" or "3RD"}`` for the "Finals" of the feed: CatiGoal lists the final as
    "1. Set" and the match for third place as "2. Set"."""
    finals = defaultdict(list)
    for m in feed.matches:
        if (number := final_set(m.league_stage, m.group_name)) is not None:
            finals[m.league_name, m.league_stage].append((number, m))
    labels = {}
    for rows in finals.values():
        teams = [cid for _, m in rows for cid in (m.team1_id, m.team2_id) if cid is not None]
        # Sets that share a team are several games of one final, not two places.
        if len(set(teams)) == len(teams) and len({number for number, _ in rows}) == len(rows):
            played = [
                (number, m)
                for number, m in rows
                if not _is_bye(m, classify_stage(m.league_stage)[0])
            ]
            labels |= {m.number: "F" if number == 1 else "3RD" for number, m in played}
    return labels


def plan_matches(plan, feed, params):
    """Plan the matches of ``plan.stages``.

    Matches in skipped/unknown stages and both-null bracket placeholders are excluded.
    """
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    idx = _stage_index(plan.stages)
    round_labels = _round_labels(feed)

    for m in feed.matches:
        abbrev = abbrev_of.get(m.league_name, m.league_name)
        entry = idx.get((abbrev, m.league_stage))
        if entry is None:
            continue
        stage, rnd = entry
        if m.team1_id is None and m.team2_id is None:
            message = f"Match {m.number} has no teams assigned (empty bracket slot); dropped."
            plan.warn("placeholder_dropped", message)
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
            field_name=m.pitch,
            last_published=m.last_published,
            stage_round_index=rnd if stage.stage_type == SWISS else None,
            group=group_name_to_int(m.group_name),
            round_label=round_labels.get(m.number, ""),
            referees=m.referees,
        )
        if _is_bye(m, stage.stage_type):
            bye = dict(home_goals=10, away_goals=0, home_points=params.points_win, away_points=0)
            plan.matches.append(PlannedMatch(is_bye=True, status="completed", **bye, **base))
            continue

        scored = m.goals1 is not None and m.goals2 is not None
        result = dict(status="scheduled")
        if params.import_scores and scored:
            if stage.stage_type == SINGLE_ELIM and m.goals1 == m.goals2:
                # The model forbids a tied knockout; import as a fixture to score here.
                message = (
                    f"Match {m.number} is a tied single-elim result "
                    f"({m.goals1}:{m.goals2}); a knockout cannot end level, "
                    f"so it was imported as a scheduled fixture to score here."
                )
                plan.warn("score_not_imported", message)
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
            message = (
                f"Match {m.number} already has a score on CatiGoal; "
                f"imported as scheduled (this app owns the result)."
            )
            plan.warn("already_scored", message)
        plan.matches.append(PlannedMatch(is_bye=False, **base, **result))


def _match_key(name):
    """A team name without case, spacing or punctuation: the interview copy is written
    "> AIR <" where the team is "AIR"."""
    return re.sub(r"[\W_]+", "", name_key(name))


def _real_team_resolver(teams):
    """``cid -> the real team's cid``: an interview entry pairs the team with a copy of it in
    the interview pseudo-league (another feed id, same name), so the copy is matched by name
    to the team in a competitive league. A team that is already real maps to itself; a name
    that is missing or shared by several real teams (of different leagues) maps to ``None``."""
    real_ids = {t.catigoal_id for t in teams}
    by_name = defaultdict(set)
    for t in teams:
        by_name[_match_key(t.name)].add(t.catigoal_id)

    def resolve(cid, name):
        if cid in real_ids:
            return cid
        found = by_name.get(_match_key(name), set())
        return next(iter(found)) if len(found) == 1 else None

    return resolve


def plan_events(plan, feed, snapshot):
    """The interview entries as draft events.

    One event per CatiGoal entry, keyed by its number. The league is set when it is one the
    import knows. The entry's team is attached as the REAL team (the one in its competitive
    league, found by name when the entry names its interview-league copy), whatever its
    league; a team that cannot be matched uniquely is reported and left off.
    An entry without a start time cannot be scheduled and is reported.
    """
    resolve = _real_team_resolver(plan.teams)
    known_leagues = {lg.abbrev for lg in plan.leagues} | snapshot.league_pk_by_abbrev.keys()
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    for m in feed.matches:
        if not is_interview(m.league_stage):
            continue
        if not m.start:
            plan.warn(
                "event_no_time", f"Entry {m.number} ({m.league_stage}) has no start time; skipped."
            )
            continue
        abbrev = abbrev_of.get(m.league_name, m.league_name)
        # The feed pairs an interview slot with a pseudo team called "INTERVIEW" (the jury).
        cids = tuple(
            cid
            for cid in (m.team1_id, m.team2_id)
            if cid is not None and feed.teams[cid].name.strip().lower() != "interview"
        )
        names = ", ".join(feed.teams[cid].name for cid in cids if cid in feed.teams)
        real = []
        for cid in cids:
            found = resolve(cid, feed.teams[cid].name) if cid in feed.teams else None
            if found is None:
                plan.warn(
                    "event_team_unmatched",
                    f"Entry {m.number}: no single team named {feed.teams[cid].name!r} "
                    "in the imported leagues; the calendar item has no team attached.",
                )
            elif found not in real:
                real.append(found)
        cids = tuple(real)
        label = f"{m.league_stage.strip()}: {names}" if names else m.league_stage.strip()
        event = PlannedEvent(
            action=Action.CREATE,
            number=m.number,
            league_abbrev=abbrev if abbrev in known_leagues else None,
            name=label[:120],
            starts_at=m.start,
            duration=m.duration,
            place=(m.pitch or "")[:120],
            last_published=m.last_published,
            team_cids=cids,
        )
        prev = snapshot.event_lastpub_by_number.get(m.number)
        if prev is not None:
            event.action = Action.SKIP if prev == m.last_published else Action.UPDATE
        plan.events.append(event)


def _date_range(feed):
    dates = [m.start.date() for m in feed.matches if m.start]
    if not dates:
        today = datetime.date.today()
        return today, today
    return min(dates), max(dates)


def _drop_unusable_fields(plan, snapshot):
    """Unset (and report) a written match's field when its league may not use it.

    ``Field.usable_by``'s rule: a field listing leagues is only theirs. Fields the
    import creates list none, so only an existing local field can refuse a league.
    """
    for m in plan.matches:
        leagues = snapshot.field_leagues_by_name.get(m.field_name)
        if m.action == Action.SKIP or not leagues or m.league_abbrev.upper() in leagues:
            continue
        plan.warn(
            FIELD_NOT_USABLE,
            f"Match {m.sequence} ({m.league_abbrev}) is on field {m.field_name!r}, which "
            f"{m.league_abbrev} may not use; it is imported without a field.",
        )
        m.field_name = None


def build_plan(feed, params, snapshot):
    plan = Plan(has_local_matches=snapshot.has_non_catigoal_matches)
    tz = params.timezone or feed.meta.timezone or "UTC"
    plan.tournament = PlannedTournament(
        row=snapshot.tournament,
        name=feed.meta.name,
        slug=feed.meta.slug.lower(),
        timezone=tz,
    )
    plan.tournament_start_date, plan.tournament_end_date = _date_range(feed)
    # Feed times are naive wall-clock, so surface both the UTC fallback and an override.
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
    if params.default_country is None and any(t.country_flagged for t in plan.teams):
        plan.blockers.append(
            ("default_country", "Some teams have no resolvable country; pick a default country.")
        )
    if not params.timezone and not feed.meta.timezone:
        plan.blockers.append(
            ("timezone", "CatiGoal published no timezone for this tournament; choose one.")
        )

    pitches = {
        m.pitch for m in feed.matches if m.pitch and not m.pitch.lower().startswith("interview")
    }
    for p in sorted(pitches):
        action = Action.SKIP if p in snapshot.field_pk_by_name else Action.CREATE
        plan.fields.append(PlannedField(action=action, name=p, short_name=p[:20]))

    plan_matches(plan, feed, params)
    for m in plan.matches:
        prev = snapshot.match_lastpub_by_seq.get(m.sequence)
        if prev is None:
            continue
        # An unchanged row still updates when scores are newly opted into and the
        # local fixture is unplayed; a result played here stays SKIP.
        if prev != m.last_published or (
            params.import_scores
            and m.status == "completed"
            and not m.is_bye
            and snapshot.match_status_by_seq.get(m.sequence) == "scheduled"
        ):
            m.action = Action.UPDATE
        else:
            m.action = Action.SKIP
    _drop_unusable_fields(plan, snapshot)
    plan_events(plan, feed, snapshot)

    # Entries carry the match group so multi-group RR stages get per-group standings.
    seen = set()
    for m in plan.matches:
        for cid in (m.home_team_cid, m.away_team_cid):
            if cid is not None and (m.stage_key, cid) not in seen:
                seen.add((m.stage_key, cid))
                plan.stage_entries.append(
                    PlannedStageEntry(stage_key=m.stage_key, catigoal_team_id=cid, group=m.group)
                )

    refnames = {name for m in feed.matches for name in m.referees}
    for first, last in sorted(refnames):
        plan.referees.append(PlannedReferee(action=Action.CREATE, first_name=first, last_name=last))

    for lg in feed.leagues:
        for raw in lg.stage_names:
            if classify_stage(raw)[0] == UNKNOWN:
                plan.warn(
                    "unknown_stage",
                    f"League {lg.abbrev}: stage {raw!r} did not classify; "
                    f"its matches were NOT imported.",
                )
    return plan
