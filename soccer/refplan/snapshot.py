"""Read the database into the planner's plain input.

Reads only, outside any lock, so it may race a writer: every match carries a fingerprint,
and apply compares it again under the tournament lock before writing.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from dataclasses import dataclass

from django.utils import timezone

from core.models import PersonAvailability, tournament_tz
from core.team_events.service import lunch_events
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
from soccer.schedule.occupancy import may_officiate, referee_event_spans
from soccer.schedule.timing import effective_match_duration, referee_staffing_for

SCOPE_DAY, SCOPE_STAGE = "day", "stage"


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
    infos: dict[int, MatchInfo]
    referees: dict[int, Referee]
    unrated: int


def scope_matches(tournament, scope: dict):
    """Scheduled, played-by-nobody-yet matches of ``tournament`` inside ``scope``."""
    matches = Match.objects.filter(
        stage__league__tournament=tournament,
        status=Match.Status.SCHEDULED,
        is_bye=False,
        scheduled_start__isnull=False,
    )
    if scope["kind"] == SCOPE_STAGE:
        matches = matches.filter(stage_id=scope["stage_id"])
    else:
        tz = tournament_tz(tournament)
        day = datetime.date.fromisoformat(scope["date"])
        start = datetime.datetime.combine(day, datetime.time(0), tzinfo=tz)
        matches = matches.filter(
            scheduled_start__gte=start, scheduled_start__lt=start + datetime.timedelta(days=1)
        )
    return (
        matches.with_timing()
        .select_related("stage__soccer_config", "stage_round", "home_team", "away_team")
        .order_by("scheduled_start", "pk")
    )


def default_plan_day(tournament) -> datetime.date | None:
    """Today's date when it still has scheduled matches, else the next day that has some."""
    tz = tournament_tz(tournament)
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
    tz = tournament_tz(tournament)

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
        for ref_id, referee in referees.items():
            if not may_officiate(
                referee,
                m,
                start,
                end,
                windows=windows.get(ref_id, ()),
                leagues=eligible.get(ref_id, ()),
                conflicts=conflicts.get(ref_id, ()),
            ):
                continue
            allowed.add((ref_id, m.pk))
            if m.stage.league_id not in wanted.get(ref_id, ()):
                unwanted.add((ref_id, m.pk))

    # Existing rows: "fill" keeps all of them; "replan" keeps pinned rows and rows whose
    # conflict a host confirmed (they conflict now and are still assigned).
    kept, roles = {}, {}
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
        else:
            roles[pair] = row.role
        infos[row.match_id].current.append(
            {"referee": row.referee_id, "role": row.role, "pinned": row.pinned, "kept": keep}
        )

    # What each referee does outside the scope: busy times (other matches, calendar items,
    # Rescue runs they judge) and, for the matches, a head start on the count.
    outside = (
        MatchReferee.objects.filter(match__stage__league__tournament=tournament)
        .exclude(match_id__in=match_ids)
        .exclude(match__status__in=Match.SLOTLESS_STATUSES)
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
    for ref_id, spans_of_ref in referee_event_spans(tournament).items():
        busy.setdefault(ref_id, []).extend((start, end) for start, end, _name in spans_of_ref)

    lunch = [
        LunchWindow(row.starts_at.astimezone(tz), row.ends_at.astimezone(tz), league_id)
        for row, league_id in lunch_events(tournament)
    ]

    plan_input = PlanInput(
        matches=p_matches,
        referees=[PRef(r.pk, r.experience_level) for r in referees.values()],
        allowed=allowed,
        kept=kept,
        roles=roles,
        unwanted=unwanted,
        fixed_busy=busy,
        fixed_count=fixed_count,
        lunch=lunch,
        weights=Weights.of(settings),
        time_limit=float(settings.time_limit_seconds),
    )
    return Snapshot(
        input=plan_input,
        infos=infos,
        referees=referees,
        unrated=sum(1 for r in referees.values() if r.experience_level is None),
    )
