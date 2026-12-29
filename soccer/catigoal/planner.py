"""Pure planner: FeedDTO + ImportParams + ExistingSnapshot -> Plan (no DB access)."""

import contextlib
import datetime
import re
from collections import defaultdict

from django.utils.translation import gettext as _

from core.affiliation import name_key
from soccer.catigoal.country import resolve_country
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
    field_not_usable_message,
)
from soccer.catigoal.stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SWISS,
    UNKNOWN,
    classify_stage,
    group_name_to_int,
    is_interview,
)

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
            raws = [raw for _pos, raw, _rnd in members]
            rounds = sorted(rnd for _pos, _raw, rnd in members if rnd is not None)
            if kind == SWISS:
                # A bare "Swiss" stage has no round numbers: seed a one-round shell
                # (Swiss matches need a stage_round) that the host can extend.
                shape = dict(
                    name="Swiss",  # not translated
                    swiss_rounds=max(rounds, default=1),
                    stage_round_indexes=rounds or [1],
                )
            elif kind == _RR_ROUNDS:
                kind = ROUND_ROBIN
                shape = dict(
                    name="Group Phase",  # not translated
                    rr_legs=1,
                    stage_round_indexes=rounds,
                )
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
                country=code or params.default_country,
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


def plan_matches(feed, stages, params):
    """``(matches, [(warning_kind, message)])``.

    Matches in skipped/unknown stages and both-null bracket placeholders are excluded.
    """
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    idx = _stage_index(stages)
    matches, warnings = [], []

    for m in feed.matches:
        abbrev = abbrev_of.get(m.league_name, m.league_name)
        entry = idx.get((abbrev, m.league_stage))
        if entry is None:
            continue
        stage, rnd = entry
        if m.team1_id is None and m.team2_id is None:
            message = _("Match %(number)s has no teams assigned (empty bracket slot); dropped.") % {
                "number": m.number
            }
            warnings.append(("placeholder_dropped", message))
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
            referees=m.referees,
        )
        if m.team1_id is None or m.team2_id is None:
            if m.team1_id is None:
                base["home_team_cid"], base["away_team_cid"] = m.team2_id, None
            bye = dict(home_goals=10, away_goals=0, home_points=params.points_win, away_points=0)
            matches.append(PlannedMatch(is_bye=True, status="completed", **bye, **base))
            continue

        scored = m.goals1 is not None and m.goals2 is not None
        result = dict(status="scheduled")
        if params.import_scores and scored:
            if stage.stage_type == SINGLE_ELIM and m.goals1 == m.goals2:
                # The model forbids a tied knockout; import as a fixture to score here.
                message = _(
                    "Match %(number)s is a tied single-elim result (%(score)s); a knockout "
                    "cannot end level, so it was imported as a scheduled fixture to score here."
                ) % {"number": m.number, "score": f"{m.goals1}:{m.goals2}"}
                warnings.append(("score_not_imported", message))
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
            message = _(
                "Match %(number)s already has a score on CatiGoal; imported as scheduled "
                "(this app owns the result)."
            ) % {"number": m.number}
            warnings.append(("already_scored", message))
        matches.append(PlannedMatch(is_bye=False, **base, **result))
    return matches, warnings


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


def plan_events(feed, snapshot, known_leagues, teams=()):
    """``(events, [(warning_kind, message)])``: the interview entries as draft events.

    One event per CatiGoal entry, keyed by its number. The league is set when it is one the
    import knows. The entry's team is attached as the REAL team (the one in its competitive
    league, found by name when the entry names its interview-league copy), whatever its
    league; a team that cannot be matched uniquely is reported and left off.
    An entry without a start time cannot be scheduled and is reported.
    """
    resolve = _real_team_resolver(teams)
    abbrev_of = {lg.name: lg.abbrev for lg in feed.leagues}
    events, warnings = [], []
    for m in feed.matches:
        if not is_interview(m.league_stage):
            continue
        if not m.start:
            warnings.append(
                (
                    "event_no_time",
                    _("Entry %(number)s (%(stage)s) has no start time; skipped.")
                    % {"number": m.number, "stage": m.league_stage},
                )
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
                warnings.append(
                    (
                        "event_team_unmatched",
                        _(
                            "Entry %(number)s: no single team named %(team)s in the imported "
                            "leagues; the calendar item has no team attached."
                        )
                        % {"number": m.number, "team": repr(feed.teams[cid].name)},
                    )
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
        events.append(event)
    return events, warnings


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


def _drop_unusable_fields(matches, snapshot, plan):
    """Unset (and report) a written match's field when its league may not use it.

    ``Field.usable_by``'s rule: a field listing leagues is only theirs. Fields the
    import creates list none, so only an existing local field can refuse a league.
    """
    for m in matches:
        leagues = snapshot.field_leagues_by_name.get(m.field_name)
        if m.action == Action.SKIP or not leagues or m.league_abbrev.upper() in leagues:
            continue
        plan.warn(
            FIELD_NOT_USABLE, field_not_usable_message(m.sequence, m.league_abbrev, m.field_name)
        )
        m.field_name = None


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
    # Feed times are naive wall-clock, so surface both the UTC fallback and an override.
    if not params.timezone and not feed.meta.timezone:
        plan.warn(
            "timezone_missing",
            _(
                "CatiGoal published no timezone for %(slug)s; defaulted to UTC. Supply a "
                "timezone to schedule correctly."
            )
            % {"slug": repr(feed.meta.slug)},
        )
    elif params.timezone and feed.meta.timezone and params.timezone != feed.meta.timezone:
        plan.warn(
            "timezone_mismatch",
            _(
                "Selected timezone %(selected)s differs from CatiGoal's published %(published)s; "
                "match times will be read as %(selected)s. Clear the override to use CatiGoal's."
            )
            % {"selected": repr(params.timezone), "published": repr(feed.meta.timezone)},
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
                _(
                    "Team %(team)s (%(affiliation)s) has no resolvable country; defaulted to "
                    "%(country)s."
                )
                % {
                    "team": repr(t.name),
                    "affiliation": repr(t.affiliation_raw),
                    "country": params.default_country or _("(unset)"),
                },
            )

    pitches = {
        m.pitch for m in feed.matches if m.pitch and not m.pitch.lower().startswith("interview")
    }
    for p in sorted(pitches):
        action = Action.SKIP if p in snapshot.field_pk_by_name else Action.CREATE
        plan.fields.append(PlannedField(action=action, name=p, short_name=p[:20]))

    matches, match_warnings = plan_matches(feed, plan.stages, params)
    for kind, message in match_warnings:
        plan.warn(kind, message)
    for m in matches:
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
    _drop_unusable_fields(matches, snapshot, plan)
    plan.matches = matches
    known = competitive | {a for a in snapshot.league_pk_by_abbrev}
    plan.events, event_warnings = plan_events(feed, snapshot, known, plan.teams)
    for kind, message in event_warnings:
        plan.warn(kind, message)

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

    for lg in feed.leagues:
        for raw in lg.stage_names:
            if classify_stage(raw)[0] == UNKNOWN:
                plan.warn(
                    "unknown_stage",
                    _(
                        "League %(league)s: stage %(stage)s did not classify; its matches were "
                        "NOT imported."
                    )
                    % {"league": lg.abbrev, "stage": repr(raw)},
                )
    return plan
