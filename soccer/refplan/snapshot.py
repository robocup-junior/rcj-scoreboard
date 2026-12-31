"""Read the database into the planner's plain input (#382 S3).

Reads only, outside any lock, so it may race a writer: every match carries a fingerprint,
and apply compares it again under the tournament lock before writing.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import zoneinfo
from dataclasses import dataclass, field

from django.utils import timezone

from core.calendar.availability import covers
from core.models import PersonAvailability, TeamEvent
from core.team_events.service import venue_events
from soccer.importance import ImportanceContext, match_importance
from soccer.models import (
    Match,
    MatchReferee,
    Referee,
    RefereeLeagueEligibility,
    RefereePlanDraft,
    RefereePlanSettings,
)
from soccer.referees.conflicts import conflict_map
from soccer.refplan.model import LunchWindow, PlanInput, PMatch, PRef, Weights
from soccer.schedule import warnings as registry
from soccer.schedule.timing import effective_match_duration, referee_staffing_for

SCOPE_ALL, SCOPE_DAY, SCOPE_STAGE = "all", "day", "stage"
SKIPPED_STATUSES = [Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT]


def match_fingerprint(match, rows) -> str:
    """What a plan for ``match`` depends on: version, slot, teams and its assignment set."""
    payload = [
        match.version,
        match.scheduled_start.isoformat() if match.scheduled_start else None,
        match.field_id,
        match.home_team_id,
        match.away_team_id,
        match.status,
        sorted((row.referee_id, row.role, row.pinned) for row in rows),
    ]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()[:16]


@dataclass
class MatchInfo:
    code: str
    start: datetime.datetime
    importance: float
    why: str
    fingerprint: str
    current: list[dict]  # {"referee": id, "role": str, "pinned": bool, "kept": bool}


@dataclass
class Snapshot:
    input: PlanInput
    matches: dict[int, Match]
    infos: dict[int, MatchInfo]
    referees: dict[int, Referee]
    fingerprint: str = ""
    unrated: int = 0
    #: A sentence for each kept referee whose hours do not cover the match.
    outside_hours: list[str] = field(default_factory=list)


def scope_matches(tournament, scope: dict):
    """Scheduled, played-by-nobody-yet matches of ``tournament`` inside ``scope``."""
    matches = Match.objects.filter(
        stage__league__tournament=tournament,
        status=Match.Status.SCHEDULED,
        is_bye=False,
        scheduled_start__isnull=False,
    )
    kind = scope.get("kind", SCOPE_ALL)
    if kind == SCOPE_STAGE:
        matches = matches.filter(stage_id=scope["stage_id"])
    elif kind == SCOPE_DAY:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day = datetime.date.fromisoformat(scope["date"])
        start = datetime.datetime.combine(day, datetime.time(0), tzinfo=tz)
        matches = matches.filter(
            scheduled_start__gte=start, scheduled_start__lt=start + datetime.timedelta(days=1)
        )
    else:
        matches = matches.filter(scheduled_start__gte=timezone.now())
    return matches.select_related(
        "stage__league__tournament__schedule_template",
        "stage__league__schedule_overrides",
        "stage__soccer_config",
        "stage_round",
        "home_team",
        "away_team",
    ).order_by("scheduled_start", "pk")


def default_plan_day(tournament) -> datetime.date | None:
    """Today's date when it still has scheduled matches, else the next day that has some."""
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    today = timezone.now().astimezone(tz).date()
    start = datetime.datetime.combine(today, datetime.time(0), tzinfo=tz)
    first = (
        Match.objects.filter(
            stage__league__tournament=tournament,
            status=Match.Status.SCHEDULED,
            is_bye=False,
            scheduled_start__gte=start,
        )
        .order_by("scheduled_start")
        .values_list("scheduled_start", flat=True)
        .first()
    )
    return first.astimezone(tz).date() if first else None


def build_snapshot(tournament, scope: dict, mode: str) -> Snapshot:
    settings = RefereePlanSettings.for_tournament(tournament)
    matches = list(scope_matches(tournament, scope))
    match_ids = {m.pk for m in matches}
    tz = zoneinfo.ZoneInfo(tournament.timezone)

    rows = list(
        MatchReferee.objects.filter(match_id__in=match_ids)
        .select_related("referee__person")
        .order_by("pk")
    )
    rows_by_match: dict[int, list] = {}
    for row in rows:
        rows_by_match.setdefault(row.match_id, []).append(row)

    importance_ctx = ImportanceContext()
    staffing: dict[int, tuple[int, int]] = {}
    p_matches, infos = [], {}
    for m in matches:
        if m.stage_id not in staffing:
            staffing[m.stage_id] = referee_staffing_for(m.stage)
        least, most = staffing[m.stage_id]
        score = match_importance(m, importance_ctx)
        end = m.scheduled_start + effective_match_duration(m)
        p_matches.append(
            PMatch(m.pk, m.scheduled_start, end, score.value, least, most, m.stage.league_id)
        )
        infos[m.pk] = MatchInfo(
            code=m.code,
            start=m.scheduled_start,
            importance=score.value,
            why=score.why,
            fingerprint=match_fingerprint(m, rows_by_match.get(m.pk, [])),
            current=[],
        )
    spans = {pm.id: (pm.start, pm.end) for pm in p_matches}

    # Referees: active ones, plus anyone whose existing row must stay.
    referees = {
        r.pk: r
        for r in Referee.objects.filter(tournament=tournament, active=True).select_related("person")
    }
    team_ids = {t for m in matches for t in (m.home_team_id, m.away_team_id) if t}
    conflicts = conflict_map(list(referees), team_ids, tournament_id=tournament.pk)
    eligible: dict[int, set[int]] = {}
    wanted: dict[int, set[int]] = {}
    for ref_id, league_id, wants in RefereeLeagueEligibility.objects.filter(
        referee__tournament=tournament
    ).values_list("referee_id", "league_id", "wants"):
        eligible.setdefault(ref_id, set()).add(league_id)
        if wants:
            wanted.setdefault(ref_id, set()).add(league_id)
    windows: dict[int, list] = {}
    for ref_id, start, end in PersonAvailability.objects.filter(
        person__referee__tournament=tournament
    ).values_list("person__referee", "starts_at", "ends_at"):
        windows.setdefault(ref_id, []).append((start, end))

    allowed = set()
    unwanted = set()
    for m in matches:
        start, end = spans[m.pk]
        for ref_id in referees:
            if m.stage.league_id not in eligible.get(ref_id, ()):
                continue
            if not covers(windows.get(ref_id, ()), start, end):
                continue
            hit = conflicts.get(ref_id, {})
            if m.home_team_id in hit or m.away_team_id in hit:
                continue
            allowed.add((ref_id, m.pk))
            if m.stage.league_id not in wanted.get(ref_id, ()):
                unwanted.add((ref_id, m.pk))

    # Existing rows: "fill" keeps all of them; "replan" keeps pinned rows and rows whose
    # conflict a host confirmed (they conflict now and are still assigned).
    kept, roles, movable = {}, {}, set()
    outside_hours = []
    matches_by_pk = {x.pk: x for x in matches}
    row_conflicts = conflict_map(
        {row.referee_id for row in rows}, team_ids, tournament_id=tournament.pk
    )
    for row in rows:
        m = matches_by_pk[row.match_id]
        hit = row_conflicts.get(row.referee_id, {})
        confirmed_conflict = m.home_team_id in hit or m.away_team_id in hit
        keep = mode == RefereePlanDraft.Mode.FILL or row.pinned or confirmed_conflict
        pair = (row.referee_id, row.match_id)
        if keep:
            kept[pair] = row.role
            referees.setdefault(row.referee_id, row.referee)
            hours = windows.get(row.referee_id, ())
            if (hours or row.hours_covered) and not covers(hours, *spans[m.pk]):
                sentence = registry.sentence(registry.REFEREE_HOURS, referee=row.referee)
                outside_hours.append(f"{m.code}: {sentence}")
        else:
            roles[pair] = row.role
            movable.add(pair)
        infos[row.match_id].current.append(
            {"referee": row.referee_id, "role": row.role, "pinned": row.pinned, "kept": keep}
        )

    # What each referee does outside the scope: busy times and a head start on the count.
    outside = (
        MatchReferee.objects.filter(match__stage__league__tournament=tournament)
        .exclude(match_id__in=match_ids)
        .exclude(match__status__in=SKIPPED_STATUSES)
        .filter(match__scheduled_start__isnull=False)
        .select_related(
            "match__stage__league__tournament__schedule_template",
            "match__stage__league__schedule_overrides",
        )
    )
    busy: dict[int, list] = {}
    fixed_count: dict[int, int] = {}
    for row in outside:
        start = row.match.scheduled_start
        busy.setdefault(row.referee_id, []).append(
            (start, start + effective_match_duration(row.match))
        )
        fixed_count[row.referee_id] = fixed_count.get(row.referee_id, 0) + 1

    lunch = [
        LunchWindow(row.starts_at.astimezone(tz), row.ends_at.astimezone(tz), league_id)
        for row, league_id in venue_events(tournament, [TeamEvent.Kind.LUNCH])
        if not row.is_info  # an info-only lunch protects nobody's break
    ]

    weights = Weights(
        coverage=settings.w_coverage,
        experienced=settings.w_experienced,
        importance_grade=settings.w_importance_grade,
        importance_extra=settings.w_importance_extra,
        composition=settings.w_composition,
        workload=settings.w_workload,
        lunch=settings.w_lunch,
        long_run=settings.w_long_run,
        stability=settings.w_stability,
        preference=settings.w_preference,
        experienced_threshold=settings.experienced_threshold,
        very_experienced_threshold=settings.very_experienced_threshold,
    )
    plan_input = PlanInput(
        matches=p_matches,
        referees=[PRef(r.pk, r.experience_level) for r in referees.values()],
        allowed=allowed,
        kept=kept,
        roles=roles,
        movable=movable,
        unwanted=unwanted,
        fixed_busy=busy,
        fixed_count=fixed_count,
        lunch=lunch,
        weights=weights,
        time_limit=float(settings.time_limit_seconds),
    )
    snapshot = Snapshot(
        input=plan_input,
        matches={m.pk: m for m in matches},
        infos=infos,
        referees=referees,
        unrated=sum(1 for r in referees.values() if r.experience_level is None),
        outside_hours=outside_hours,
    )
    snapshot.fingerprint = _fingerprint(snapshot, scope, mode)
    return snapshot


def _fingerprint(snapshot: Snapshot, scope: dict, mode: str) -> str:
    data = snapshot.input
    payload = {
        "scope": scope,
        "mode": mode,
        "matches": [
            [m.id, m.start.isoformat(), m.end.isoformat(), m.importance, m.min_refs, m.max_refs]
            for m in data.matches
        ],
        "referees": [[r.id, str(r.grade)] for r in data.referees],
        "allowed": sorted(data.allowed),
        "kept": sorted([*pair, role] for pair, role in data.kept.items()),
        "movable": sorted(data.movable),
        "unwanted": sorted(data.unwanted),
        "busy": {
            str(ref): [[s.isoformat(), e.isoformat()] for s, e in spans]
            for ref, spans in sorted(data.fixed_busy.items())
        },
        "match_fingerprints": {str(k): v.fingerprint for k, v in sorted(snapshot.infos.items())},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
