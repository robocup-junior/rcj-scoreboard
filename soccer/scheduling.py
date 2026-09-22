"""Greedy auto-placement of a stage's unscheduled matches onto venues and referees."""

from __future__ import annotations

import datetime
import enum
import logging
import zoneinfo
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypedDict

from django.db import transaction

from core.models import Stage
from soccer.fixtures.common import actor_context
from soccer.models import (
    SOCCER_LEAGUE_APP,
    Match,
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    ScheduleTemplate,
    VenueAvailability,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from core.models import User, Venue

Interval = tuple[datetime.datetime, datetime.datetime]


def effective_match_duration(match: Match) -> datetime.timedelta:
    """``match.duration`` or the tournament template default."""
    if match.duration is not None:
        return match.duration
    return match.stage.league.tournament.schedule_template.default_match_duration


class UnplacedReason(enum.Enum):
    TEAMS_NOT_RESOLVED = "teams_not_resolved"
    NO_VALID_SLOT = "no_valid_slot"
    INSUFFICIENT_REFEREES = "insufficient_referees"


class InsufficientRefereesDetail(TypedDict):
    available: int
    required: int
    attempted_start_iso: str
    attempted_venue_id: int
    attempted_venue_name: str


@dataclass(frozen=True)
class Unplaced:
    match: Match
    reason: UnplacedReason
    detail: dict | InsufficientRefereesDetail = field(default_factory=dict)


@dataclass(frozen=True)
class PlannedPlacement:
    match: Match
    start: datetime.datetime
    venue: Venue
    assignments: list[tuple[Referee, MatchReferee.Role]]


@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]
    placed: list[PlannedPlacement] = field(default_factory=list)


@dataclass
class SchedulingState:
    """Tournament-wide occupancy snapshot, mutated in memory as matches are placed."""

    template: ScheduleTemplate
    eligible_venues: list[tuple[Venue, list[Interval]]]
    venue_occupancy: dict[int, list[Interval]]
    team_occupancy: dict[int, list[Interval]]
    ref_occupancy: dict[int, list[Interval]]
    ref_match_count: dict[int, int]
    active_referees: list[Referee]
    ref_eligible_league_ids: dict[int, set[int]]
    ref_availability: dict[int, list[Interval]]
    ref_team_conflicts: dict[int, set[int]]

    def add_placement(self, placement: PlannedPlacement) -> None:
        match, venue = placement.match, placement.venue
        span = (placement.start, placement.start + effective_match_duration(match))
        self.venue_occupancy.setdefault(venue.id, []).append(span)
        for tid in (match.home_team_id, match.away_team_id):
            if tid is not None:
                self.team_occupancy.setdefault(tid, []).append(span)
        for ref, _role in placement.assignments:
            self.ref_occupancy.setdefault(ref.id, []).append(span)
            self.ref_match_count[ref.id] = self.ref_match_count.get(ref.id, 0) + 1


def _overlaps(start, end, intervals, pad=datetime.timedelta(0)):
    """True if ``[start, end)`` collides with any interval once ``pad`` is added on both sides."""
    return any(not (end + pad <= s or start >= e + pad) for s, e in intervals)


def _ref_eligible_for_slot(
    *,
    ref: Referee,
    match: Match,
    start: datetime.datetime,
    match_duration: datetime.timedelta,
    state: SchedulingState,
) -> bool:
    """In-memory mirror of ``MatchReferee.clean``; keep the two in step."""
    if not ref.active:
        return False
    if match.stage.league_id not in state.ref_eligible_league_ids.get(ref.id, set()):
        return False
    end = start + match_duration
    if not any(ws <= start and we >= end for ws, we in state.ref_availability.get(ref.id, [])):
        return False
    conflicts = state.ref_team_conflicts.get(ref.id, set())
    if match.home_team_id in conflicts or match.away_team_id in conflicts:
        return False
    return not _overlaps(start, end, state.ref_occupancy.get(ref.id, []))


def _round_up_to_minute(dt: datetime.datetime) -> datetime.datetime:
    if dt.second == 0 and dt.microsecond == 0:
        return dt
    return dt.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)


def _earliest_valid_start(
    *,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
    duration: datetime.timedelta,
    venue_occupancy_in_window: list[Interval],
    team_occupancy_combined: list[Interval],
    break_between_matches: datetime.timedelta,
) -> datetime.datetime | None:
    """Earliest whole-minute start in the window clear of venue (+break) and team blockers."""
    start = window_start
    while start + duration <= window_end:
        end = start + duration
        blockers = [
            ve + break_between_matches
            for vs, ve in venue_occupancy_in_window
            if not (end + break_between_matches <= vs or start >= ve + break_between_matches)
        ] + [te for ts, te in team_occupancy_combined if not (end <= ts or start >= te)]
        if not blockers:
            rounded = _round_up_to_minute(start)
            return rounded if rounded + duration <= window_end else None
        start = max(blockers)
    return None


def _by_key(rows, key, value):
    out: dict = {}
    for row in rows:
        out.setdefault(row[key], []).append(value(row))
    return out


def _build_preload(stage):
    """Load every tournament-wide fact the fill loop needs in a handful of queries."""
    tournament = stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)

    eligible_venues = []
    for venue in tournament.venues.prefetch_related("leagues", "availability"):
        league_ids = [lg.id for lg in venue.leagues.all()]
        if league_ids and stage.league_id not in league_ids:
            continue
        windows = [
            (
                datetime.datetime.combine(va.date, va.starts_at, tzinfo=tz),
                datetime.datetime.combine(va.date, va.ends_at, tzinfo=tz),
            )
            for va in venue.availability.all()
        ]
        eligible_venues.append((venue, windows))

    venue_occupancy: dict[int, list[Interval]] = {}
    team_occupancy: dict[int, list[Interval]] = {}
    scheduled = Match.objects.filter(
        stage__league__tournament=tournament, scheduled_start__isnull=False, venue__isnull=False
    ).select_related("stage")
    for m in scheduled:
        span = (m.scheduled_start, m.scheduled_start + effective_match_duration(m))
        venue_occupancy.setdefault(m.venue_id, []).append(span)
        for tid in (m.home_team_id, m.away_team_id):
            if tid is not None:
                team_occupancy.setdefault(tid, []).append(span)

    ref_occupancy: dict[int, list[Interval]] = {}
    ref_match_count: dict[int, int] = {}
    assignments = MatchReferee.objects.filter(
        match__stage__league__tournament=tournament, match__scheduled_start__isnull=False
    ).select_related("match")
    for mr in assignments:
        m = mr.match
        ref_occupancy.setdefault(mr.referee_id, []).append(
            (m.scheduled_start, m.scheduled_start + effective_match_duration(m))
        )
        ref_match_count[mr.referee_id] = ref_match_count.get(mr.referee_id, 0) + 1

    ref_rows = {"referee__tournament": tournament}
    eligibilities = _by_key(
        RefereeLeagueEligibility.objects.filter(**ref_rows).values("referee_id", "league_id"),
        "referee_id",
        lambda r: r["league_id"],
    )
    conflicts = _by_key(
        RefereeTeamConflict.objects.filter(**ref_rows).values("referee_id", "team_id"),
        "referee_id",
        lambda r: r["team_id"],
    )
    return SchedulingState(
        template=tournament.schedule_template,
        eligible_venues=eligible_venues,
        venue_occupancy=venue_occupancy,
        team_occupancy=team_occupancy,
        ref_occupancy=ref_occupancy,
        ref_match_count=ref_match_count,
        active_referees=list(Referee.objects.filter(tournament=tournament, active=True)),
        ref_eligible_league_ids={k: set(v) for k, v in eligibilities.items()},
        ref_availability=_by_key(
            RefereeAvailability.objects.filter(**ref_rows).values(
                "referee_id", "starts_at", "ends_at"
            ),
            "referee_id",
            lambda r: (r["starts_at"], r["ends_at"]),
        ),
        ref_team_conflicts={k: set(v) for k, v in conflicts.items()},
    )


def _candidates_for_match(match, state: SchedulingState):
    """``(start, venue)`` candidates across eligible venues, earliest first."""
    duration = effective_match_duration(match)
    team_combined = state.team_occupancy.get(match.home_team_id, []) + state.team_occupancy.get(
        match.away_team_id, []
    )
    candidates = []
    for venue, windows in state.eligible_venues:
        for ws, we in windows:
            start = _earliest_valid_start(
                window_start=ws,
                window_end=we,
                duration=duration,
                venue_occupancy_in_window=[
                    (vs, ve)
                    for vs, ve in state.venue_occupancy.get(venue.id, [])
                    if ve > ws and vs < we
                ],
                team_occupancy_combined=[
                    (ts, te) for ts, te in team_combined if te > ws and ts < we
                ],
                break_between_matches=state.template.break_between_matches,
            )
            if start is not None:
                candidates.append((start, venue))
    candidates.sort(key=lambda c: (c[0], c[1].pk))
    return candidates


def _pick_referees(match, start, state: SchedulingState, n_referees_per_match):
    """Up to N eligible referees, least-loaded first; the first is MAIN, the rest ASSISTANT."""
    duration = effective_match_duration(match)
    eligible = [
        ref
        for ref in state.active_referees
        if _ref_eligible_for_slot(
            ref=ref, match=match, start=start, match_duration=duration, state=state
        )
    ]
    eligible.sort(
        key=lambda r: (
            state.ref_match_count.get(r.id, 0),
            r.position is None,
            r.position or 0,
            r.last_name,
            r.first_name,
            r.id,
        )
    )
    return [
        (ref, MatchReferee.Role.MAIN if i == 0 else MatchReferee.Role.ASSISTANT)
        for i, ref in enumerate(eligible[:n_referees_per_match])
    ]


def _place_match(placement: PlannedPlacement) -> None:
    match = placement.match
    match.scheduled_start = placement.start
    match.venue = placement.venue
    match.save(update_fields=["scheduled_start", "venue"])
    MatchReferee.objects.bulk_create(
        [MatchReferee(match=match, referee=ref, role=role) for ref, role in placement.assignments]
    )


def _attempt_match(match, state, n_referees_per_match) -> PlannedPlacement | Unplaced:
    """Decide one match without mutating state or the DB."""
    if match.home_team_id is None or match.away_team_id is None:
        return Unplaced(match=match, reason=UnplacedReason.TEAMS_NOT_RESOLVED)
    candidates = _candidates_for_match(match, state)
    if not candidates:
        return Unplaced(match=match, reason=UnplacedReason.NO_VALID_SLOT)
    start, venue = candidates[0]
    assignments = _pick_referees(match, start, state, n_referees_per_match)
    if len(assignments) < n_referees_per_match:
        detail: InsufficientRefereesDetail = {
            "available": len(assignments),
            "required": n_referees_per_match,
            "attempted_start_iso": start.isoformat(),
            "attempted_venue_id": venue.id,
            "attempted_venue_name": venue.name,
        }
        return Unplaced(match=match, reason=UnplacedReason.INSUFFICIENT_REFEREES, detail=detail)
    return PlannedPlacement(match=match, start=start, venue=venue, assignments=assignments)


def _fill(stage, *, n_referees_per_match, mode, persist) -> AutoplaceReport:
    if persist and mode == "reset":
        MatchReferee.objects.filter(
            match__stage=stage, match__status=Match.Status.SCHEDULED
        ).delete()
        Match.objects.filter(stage=stage, status=Match.Status.SCHEDULED).update(
            scheduled_start=None, venue=None
        )
    state = _build_preload(stage)
    pending = (
        Match.objects.filter(
            stage=stage, status=Match.Status.SCHEDULED, scheduled_start__isnull=True
        )
        .select_related("stage__league__tournament", "home_team", "away_team")
        .order_by("sequence", "id")
    )
    report = AutoplaceReport(placed_count=0, unplaced=[])
    for match in pending:
        outcome = _attempt_match(match, state, n_referees_per_match)
        if isinstance(outcome, Unplaced):
            # Dry runs fire on every confirm-page GET, so log them quietly.
            (logger.warning if persist else logger.debug)(
                "autoplace.unplaced match=%s reason=%s detail=%s dry_run=%s",
                match.pk,
                outcome.reason.value,
                outcome.detail,
                not persist,
            )
            report.unplaced.append(outcome)
            continue
        if persist:
            _place_match(outcome)
        state.add_placement(outcome)
        report.placed.append(outcome)
        report.placed_count += 1
    return report


def _lock_tournament_rows(stage) -> None:
    Stage.objects.select_for_update().filter(pk=stage.pk).first()
    list(Match.objects.select_for_update().filter(stage=stage).order_by("pk"))
    tournament = stage.league.tournament
    list(
        VenueAvailability.objects.select_for_update()
        .filter(venue__tournament=tournament)
        .order_by("pk")
    )
    list(
        RefereeAvailability.objects.select_for_update()
        .filter(referee__tournament=tournament)
        .order_by("pk")
    )


def _run(stage, *, n_referees_per_match, mode, persist, actor) -> AutoplaceReport:
    log = logger.info if persist else logger.debug
    log(
        "autoplace.start stage=%s tournament=%s mode=%s n_refs=%d actor=%s persist=%s",
        stage.pk,
        stage.league.tournament_id,
        mode,
        n_referees_per_match,
        getattr(actor, "pk", None),
        persist,
    )
    kwargs = dict(n_referees_per_match=n_referees_per_match, mode=mode, persist=persist)
    if persist:
        with transaction.atomic(), actor_context(actor):
            _lock_tournament_rows(stage)
            report = _fill(stage, **kwargs)
    else:
        report = _fill(stage, **kwargs)
    log(
        "autoplace.end stage=%s placed=%d unplaced=%d persist=%s",
        stage.pk,
        report.placed_count,
        len(report.unplaced),
        persist,
    )
    return report


def _validate_inputs(stage, n_referees_per_match):
    if n_referees_per_match < 1:
        raise ValueError(f"n_referees_per_match must be >= 1, got {n_referees_per_match}")
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    tournament = stage.league.tournament
    try:
        template = tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {tournament.pk} has no ScheduleTemplate; cannot auto-place."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")
    try:
        zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"tournament {tournament.pk} has invalid timezone "
            f"{tournament.timezone!r}; cannot auto-place."
        ) from exc


def autoplace_stage(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
) -> AutoplaceReport:
    """Place the stage's unscheduled matches; ``reset`` first clears scheduled ones."""
    _validate_inputs(stage, n_referees_per_match)
    if mode not in ("fill", "reset"):
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")
    return _run(
        stage, n_referees_per_match=n_referees_per_match, mode=mode, persist=True, actor=actor
    )


def predict_autoplace(stage: Stage, *, n_referees_per_match: int = 1) -> AutoplaceReport:
    """Dry run of ``autoplace_stage(mode="fill")``: no writes, locks or audit entries."""
    _validate_inputs(stage, n_referees_per_match)
    return _run(
        stage, n_referees_per_match=n_referees_per_match, mode="fill", persist=False, actor=None
    )
