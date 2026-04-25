"""Auto-placement algorithm for soccer matches (spec §9, issue #26).

See docs/superpowers/specs/2026-04-22-auto-placement-design.md.

Exposes four reusable primitives consumed by both the greedy auto-placer
and the future quick-edit / batch-shift UIs (#42):

- :func:`effective_match_duration`
- :func:`check_venue_slot`
- :func:`check_team_availability`
- :func:`check_referee_eligibility`

Plus the top-level :func:`autoplace_stage`. All DB-bound operations run
inside ``transaction.atomic`` with the locking posture pinned in
umbrella spec §10.5.

Known limitation: DST transitions inside a ``VenueAvailability`` window
resolve via ``zoneinfo`` defaults (``fold=0``). RCJ events rarely span
DST; see spec §12.
"""

from __future__ import annotations

import datetime
import enum
import logging
import zoneinfo
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypedDict

from django.db import transaction

from soccer.fixtures.common import actor_context
from soccer.models import SOCCER_LEAGUE_APP

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from django.contrib.auth.models import User

    from core.models import Stage, Venue
    from soccer.models import Match, MatchReferee, Referee


# Public API (spec §6b primitives + §3 orchestrator + §10 report types).
# Underscore-prefixed helpers (_earliest_valid_start, _build_preload,
# _iter_candidates_for_match, _pick_referees, _place_match,
# _ref_eligible_for_slot, _record_unplaced, _round_up_to_minute,
# _window_to_aware) are internal and not part of the contract.
__all__ = [
    "AutoplaceReport",
    "InsufficientRefereesDetail",
    "PlannedPlacement",
    "SchedulingState",
    "SlotCheckResult",
    "Unplaced",
    "UnplacedReason",
    "autoplace_stage",
    "check_referee_eligibility",
    "check_team_availability",
    "check_venue_slot",
    "effective_match_duration",
    "predict_autoplace",
]


def effective_match_duration(match: Match) -> datetime.timedelta:
    """Resolve a match's effective duration.

    Chain (spec §9): ``match.duration`` → ``ScheduleTemplate
    .default_match_duration``. When #41 lands, a ``LeagueScheduleOverrides``
    check will slot in between. Both the scheduler and
    :meth:`MatchReferee.clean` consume this resolver so the two stay in
    lockstep when a host customizes the template.
    """
    if match.duration is not None:
        return match.duration
    return match.stage.league.tournament.schedule_template.default_match_duration


class UnplacedReason(enum.Enum):
    TEAMS_NOT_RESOLVED = "teams_not_resolved"
    NO_VALID_SLOT = "no_valid_slot"
    INSUFFICIENT_REFEREES = "insufficient_referees"


class InsufficientRefereesDetail(TypedDict):
    """Detail payload when UnplacedReason.INSUFFICIENT_REFEREES fires.

    See spec §10 report shape. Other reasons carry an empty detail dict.
    """

    available: int
    required: int
    attempted_start_iso: str
    attempted_venue_id: int
    attempted_venue_name: str


@dataclass(frozen=True)
class Unplaced:
    """A single match the algorithm could not place. See spec §10 for
    the detail-schema-per-reason table."""

    match: Match
    reason: UnplacedReason
    detail: dict | InsufficientRefereesDetail = field(default_factory=dict)


@dataclass(frozen=True)
class PlannedPlacement:
    """A proposed placement decision. Returned (in a list) by
    :func:`autoplace_stage` and :func:`predict_autoplace` so callers
    that want to preview / log / display per-match outcomes can do so
    without re-running the algorithm.

    ``assignments`` is the same shape :func:`_pick_referees` returns:
    a list of ``(Referee, MatchReferee.Role)`` tuples in pick order.
    """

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
    """Mutable state threaded through the greedy fill loop.

    Built once by :func:`_build_preload` from a transaction-locked
    snapshot of the tournament, then mutated in-place by
    :meth:`add_placement` each time a match is scheduled.
    """

    tournament: object  # core.Tournament; kept untyped to avoid a runtime import
    template: object  # soccer.ScheduleTemplate
    tz: zoneinfo.ZoneInfo
    eligible_venues: list[
        tuple[object, list[int], list[tuple[datetime.datetime, datetime.datetime]]]
    ]
    venue_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]]
    team_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]]
    ref_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]]
    ref_match_count: dict[int, int]
    active_referees: list
    # Preloaded referee relations. Populated once by _build_preload and
    # read by _ref_eligible_for_slot to keep per-(ref, match) eligibility
    # checks O(1) in memory rather than three DB round-trips under the
    # SELECT FOR UPDATE locks.
    ref_eligible_league_ids: dict[int, set[int]]
    ref_availability: dict[int, list[tuple[datetime.datetime, datetime.datetime]]]
    ref_team_conflicts: dict[int, set[int]]

    def add_placement(
        self,
        *,
        match,
        start: datetime.datetime,
        end: datetime.datetime,
        venue,
        referee_ids: list[int],
    ) -> None:
        """Update all in-memory occupancy maps after a successful placement."""
        self.venue_occupancy.setdefault(venue.id, []).append((start, end))
        for tid in (match.home_team_id, match.away_team_id):
            if tid is not None:
                self.team_occupancy.setdefault(tid, []).append((start, end))
        for ref_id in referee_ids:
            self.ref_occupancy.setdefault(ref_id, []).append((start, end))
            self.ref_match_count[ref_id] = self.ref_match_count.get(ref_id, 0) + 1


@dataclass(frozen=True)
class SlotCheckResult:
    """Return type for the reusable slot-check primitives.

    ``ok`` is True on pass. ``reason`` is one of a small set of string
    codes on fail — never a free-form message. UI consumers map the
    code to display text. See spec §6b.
    """

    ok: bool
    reason: str | None = None


def check_venue_slot(
    *,
    match_duration: datetime.timedelta,
    match_league_id: int,
    venue_league_ids: list[int],
    start: datetime.datetime,
    availability_windows: list[tuple[datetime.datetime, datetime.datetime]],
    venue_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
    break_between_matches: datetime.timedelta,
) -> SlotCheckResult:
    """Check whether ``start`` on this venue is a legal slot for a match
    of ``match_duration``.

    Enforces umbrella spec §9.2 bullets 1 (window), 2 (venue overlap +
    break), 4 (venue league filter; empty ``venue_league_ids`` means
    universal). Does NOT check team overlap — use
    :func:`check_team_availability` for that.
    """
    if venue_league_ids and match_league_id not in venue_league_ids:
        return SlotCheckResult(ok=False, reason="league_mismatch")

    end = start + match_duration
    in_window = any(ws <= start and end <= we for ws, we in availability_windows)
    if not in_window:
        return SlotCheckResult(ok=False, reason="outside_window")

    for vs, ve in venue_occupancy:
        if end + break_between_matches <= vs:
            continue
        if start >= ve + break_between_matches:
            continue
        return SlotCheckResult(ok=False, reason="venue_occupied")

    return SlotCheckResult(ok=True)


def check_team_availability(
    *,
    match_duration: datetime.timedelta,
    start: datetime.datetime,
    home_team_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
    away_team_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
) -> SlotCheckResult:
    """Check whether both teams are free during ``[start, start + match_duration]``.

    Spec §5.3 step 5: team overlap uses the bare game interval, NOT the
    break-padded venue interval. Umbrella §9.6 excludes "rest between a
    team's matches" as a hard constraint.
    """
    end = start + match_duration
    for ts, te in home_team_occupancy:
        if end <= ts or start >= te:
            continue
        return SlotCheckResult(ok=False, reason="home_team_overlap")
    for ts, te in away_team_occupancy:
        if end <= ts or start >= te:
            continue
        return SlotCheckResult(ok=False, reason="away_team_overlap")
    return SlotCheckResult(ok=True)


# MatchReferee.clean (soccer/models.py:1444-1561) has these checks:
#   (1)  match.scheduled_start must be set
#   (1a) match.scheduled_start must be aware
#   (2)  match is not a bye
#   (3)  referee.active
#   (4)  referee.tournament == match.stage.league.tournament
#   (5)  referee has availability covering [start, end]
#   (6)  referee has league eligibility for match.stage.league
#   (7)  referee is not conflicted with either team
#
# check_referee_eligibility mirrors (3), (5), (6), (7).
# Branches (1), (1a), (2), and (4) are structurally guaranteed
# by callers:
#   - (1):  _place_match sets scheduled_start immediately before bulk_create.
#   - (1a): _window_to_aware constructs aware datetimes from the
#           tournament timezone; no naive values enter the loop.
#   - (2):  byes have status=completed and are filtered from the
#           pending list by the Match.Status.SCHEDULED clause.
#   - (4):  _build_preload filters Referee.objects by tournament, so
#           every referee reaching this primitive shares the match's
#           tournament.
#
# If a new branch is added to MatchReferee.clean, either mirror it
# here OR document why the structural guarantee covers it.
def check_referee_eligibility(
    *,
    referee: Referee,
    match: Match,
    start: datetime.datetime,
    match_duration: datetime.timedelta,
    ref_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
) -> SlotCheckResult:
    """Mirror of every ``MatchReferee.clean`` branch except the two
    (match scheduled / not bye) that are structurally guaranteed by
    callers of this primitive.

    Reason codes: ``inactive``, ``league_not_eligible``,
    ``no_availability``, ``team_conflict``, ``double_booked``.
    """
    if not referee.active:
        return SlotCheckResult(ok=False, reason="inactive")

    # Branch 6: league eligibility.
    if not referee.league_eligibilities.filter(league_id=match.stage.league_id).exists():
        return SlotCheckResult(ok=False, reason="league_not_eligible")

    # Branch 5: availability window covers [start, end].
    end = start + match_duration
    if not referee.availability.filter(starts_at__lte=start, ends_at__gte=end).exists():
        return SlotCheckResult(ok=False, reason="no_availability")

    # Branch 7: team conflicts.
    team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
    if team_ids and referee.conflicts.filter(team_id__in=team_ids).exists():
        return SlotCheckResult(ok=False, reason="team_conflict")

    for rs, re_ in ref_occupancy:
        if end <= rs or start >= re_:
            continue
        return SlotCheckResult(ok=False, reason="double_booked")

    return SlotCheckResult(ok=True)


def _round_up_to_minute(dt: datetime.datetime) -> datetime.datetime:
    """Round an aware datetime up to the next whole minute.

    If already whole-minute (second == microsecond == 0), return unchanged.
    """
    if dt.second == 0 and dt.microsecond == 0:
        return dt
    return dt.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)


def _earliest_valid_start(
    *,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
    duration: datetime.timedelta,
    venue_occupancy_in_window: list[tuple[datetime.datetime, datetime.datetime]],
    team_occupancy_combined: list[tuple[datetime.datetime, datetime.datetime]],
    break_between_matches: datetime.timedelta,
) -> datetime.datetime | None:
    """Return the earliest aware datetime S in this window such that:

    - ``S >= window_start`` and ``S + duration <= window_end``;
    - for every ``(vs, ve)`` in ``venue_occupancy_in_window``:
      ``S >= ve + break`` OR ``S + duration + break <= vs``;
    - for every ``(ts, te)`` in ``team_occupancy_combined``:
      ``S >= te`` OR ``S + duration <= ts``.

    Returns ``None`` if no such S exists. Rounds the returned start up
    to the next whole minute (spec §5.3 pseudocode).
    """
    start = window_start
    while start + duration <= window_end:
        conflict_end: datetime.datetime | None = None
        for vs, ve in venue_occupancy_in_window:
            if start + duration + break_between_matches <= vs:
                continue
            if start >= ve + break_between_matches:
                continue
            cand = ve + break_between_matches
            conflict_end = cand if conflict_end is None else max(conflict_end, cand)
        for ts, te in team_occupancy_combined:
            if start + duration <= ts:
                continue
            if start >= te:
                continue
            conflict_end = te if conflict_end is None else max(conflict_end, te)
        if conflict_end is None:
            rounded = _round_up_to_minute(start)
            # Rounding may push us past window_end; re-check.
            if rounded + duration <= window_end:
                return rounded
            return None
        start = conflict_end
    return None


def _window_to_aware(
    date: datetime.date,
    time_of_day: datetime.time,
    tz: zoneinfo.ZoneInfo,
) -> datetime.datetime:
    """Combine a ``VenueAvailability`` date + naive time in the
    tournament's timezone into an aware datetime. DST caveat in module
    docstring."""
    return datetime.datetime.combine(date, time_of_day, tzinfo=tz)


def _build_preload(stage):
    """Gather all tournament-wide state the fill loop needs. One pass
    per collection; all querysets pre-fetched."""
    from soccer.models import (
        Match,
        MatchReferee,
        Referee,
        RefereeAvailability,
        RefereeLeagueEligibility,
        RefereeTeamConflict,
    )

    tournament = stage.league.tournament
    template = tournament.schedule_template
    tz = zoneinfo.ZoneInfo(tournament.timezone)

    eligible_venues = []
    for v in tournament.venues.prefetch_related("leagues", "availability"):
        league_ids = [lg.id for lg in v.leagues.all()]
        if league_ids and stage.league_id not in league_ids:
            continue
        windows = [
            (
                _window_to_aware(va.date, va.starts_at, tz),
                _window_to_aware(va.date, va.ends_at, tz),
            )
            for va in v.availability.all()
        ]
        eligible_venues.append((v, league_ids, windows))

    # Tournament-wide match occupancy.
    scheduled_matches = Match.objects.filter(
        stage__league__tournament=tournament,
        scheduled_start__isnull=False,
        venue__isnull=False,
    ).select_related("stage")
    venue_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    team_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    for m in scheduled_matches:
        end = m.scheduled_start + effective_match_duration(m)
        venue_occupancy.setdefault(m.venue_id, []).append((m.scheduled_start, end))
        for tid in (m.home_team_id, m.away_team_id):
            if tid is not None:
                team_occupancy.setdefault(tid, []).append((m.scheduled_start, end))

    # Tournament-wide ref occupancy + match count.
    ref_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    ref_match_count: dict[int, int] = {}
    existing_assignments = MatchReferee.objects.filter(
        match__stage__league__tournament=tournament,
        match__scheduled_start__isnull=False,
    ).select_related("match")
    for mr in existing_assignments:
        end = mr.match.scheduled_start + effective_match_duration(mr.match)
        ref_occupancy.setdefault(mr.referee_id, []).append((mr.match.scheduled_start, end))
        ref_match_count[mr.referee_id] = ref_match_count.get(mr.referee_id, 0) + 1

    active_referees = list(Referee.objects.filter(tournament=tournament, active=True))

    # Preload referee relations once so _ref_eligible_for_slot can answer
    # in memory from the state dict rather than round-tripping under the
    # SELECT FOR UPDATE locks. Filter by tournament so we don't pay for
    # other tournaments' referees.
    ref_eligible_league_ids: dict[int, set[int]] = {}
    for elig in RefereeLeagueEligibility.objects.filter(
        referee__tournament=tournament,
    ).values("referee_id", "league_id"):
        ref_eligible_league_ids.setdefault(elig["referee_id"], set()).add(elig["league_id"])

    ref_availability: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    for ra in RefereeAvailability.objects.filter(
        referee__tournament=tournament,
    ).values("referee_id", "starts_at", "ends_at"):
        ref_availability.setdefault(ra["referee_id"], []).append((ra["starts_at"], ra["ends_at"]))

    ref_team_conflicts: dict[int, set[int]] = {}
    for conflict in RefereeTeamConflict.objects.filter(
        referee__tournament=tournament,
    ).values("referee_id", "team_id"):
        ref_team_conflicts.setdefault(conflict["referee_id"], set()).add(conflict["team_id"])

    return SchedulingState(
        tournament=tournament,
        template=template,
        tz=tz,
        eligible_venues=eligible_venues,
        venue_occupancy=venue_occupancy,
        team_occupancy=team_occupancy,
        ref_occupancy=ref_occupancy,
        ref_match_count=ref_match_count,
        active_referees=active_referees,
        ref_eligible_league_ids=ref_eligible_league_ids,
        ref_availability=ref_availability,
        ref_team_conflicts=ref_team_conflicts,
    )


def _iter_candidates_for_match(match, state: SchedulingState):
    """Yield (start, venue) candidate tuples across all eligible venues,
    sorted by (start, venue.pk). Uses _earliest_valid_start per window."""
    duration = effective_match_duration(match)
    break_ = state.template.break_between_matches
    home_occ = state.team_occupancy.get(match.home_team_id, [])
    away_occ = state.team_occupancy.get(match.away_team_id, [])
    team_combined = home_occ + away_occ

    candidates = []
    for venue, _league_ids, windows in state.eligible_venues:
        for ws, we in windows:
            in_window_venue = [
                (vs, ve)
                for vs, ve in state.venue_occupancy.get(venue.id, [])
                if ve > ws and vs < we
            ]
            in_window_team = [(ts, te) for ts, te in team_combined if te > ws and ts < we]
            start = _earliest_valid_start(
                window_start=ws,
                window_end=we,
                duration=duration,
                venue_occupancy_in_window=in_window_venue,
                team_occupancy_combined=in_window_team,
                break_between_matches=break_,
            )
            if start is not None:
                candidates.append((start, venue))
    candidates.sort(key=lambda c: (c[0], c[1].pk))
    return candidates


def _ref_eligible_for_slot(
    *,
    ref: Referee,
    match: Match,
    start: datetime.datetime,
    match_duration: datetime.timedelta,
    state: SchedulingState,
) -> bool:
    """Pre-loaded fast path — mirrors :func:`check_referee_eligibility`
    but reads from :class:`SchedulingState` instead of the DB. Used
    inside the greedy loop to keep lock-held DB traffic down.

    Full parity tested against ``check_referee_eligibility`` in
    ``TestRefereeFastPathParity``.
    """
    if not ref.active:
        return False
    if match.stage.league_id not in state.ref_eligible_league_ids.get(ref.id, set()):
        return False
    end = start + match_duration
    windows = state.ref_availability.get(ref.id, [])
    if not any(ws <= start and we >= end for ws, we in windows):
        return False
    conflicts = state.ref_team_conflicts.get(ref.id, set())
    for tid in (match.home_team_id, match.away_team_id):
        if tid is not None and tid in conflicts:
            return False
    for rs, re_ in state.ref_occupancy.get(ref.id, []):
        if end <= rs or start >= re_:
            continue
        return False
    return True


def _pick_referees(
    match,
    start,
    state: SchedulingState,
    n_referees_per_match,
):
    """Return a list of (referee, role) pairs, up to n_referees_per_match.

    Sort key: (ref_match_count asc, position nulls_last, last_name,
    first_name, id). Role: first=MAIN, rest=ASSISTANT. (No RESERVE —
    operators curate reserves.)
    """
    from soccer.models import MatchReferee

    duration = effective_match_duration(match)
    eligible = []
    for ref in state.active_referees:
        if _ref_eligible_for_slot(
            ref=ref,
            match=match,
            start=start,
            match_duration=duration,
            state=state,
        ):
            eligible.append(ref)

    eligible.sort(
        key=lambda r: (
            state.ref_match_count.get(r.id, 0),
            1 if r.position is None else 0,
            r.position if r.position is not None else 0,
            r.last_name,
            r.first_name,
            r.id,
        )
    )
    picks = eligible[:n_referees_per_match]
    assignments = []
    for i, ref in enumerate(picks):
        role = MatchReferee.Role.MAIN if i == 0 else MatchReferee.Role.ASSISTANT
        assignments.append((ref, role))
    return assignments


def _place_match(match, start, venue, assignments, state: SchedulingState):
    """Persist a single placement decision + update in-memory state."""
    from soccer.models import MatchReferee

    duration = effective_match_duration(match)
    end = start + duration

    match.scheduled_start = start
    match.venue = venue
    match.save(update_fields=["scheduled_start", "venue"])

    MatchReferee.objects.bulk_create(
        [MatchReferee(match=match, referee=ref, role=role) for ref, role in assignments]
    )

    state.add_placement(
        match=match,
        start=start,
        end=end,
        venue=venue,
        referee_ids=[ref.id for ref, _role in assignments],
    )


def _record_unplaced(
    match: Match,
    reason: UnplacedReason,
    detail: dict,
    unplaced: list[Unplaced],
    *,
    dry_run: bool = False,
) -> None:
    """Append an :class:`Unplaced` entry AND emit a log line.

    The real run logs at WARNING (operator-actionable: a persisted
    decision left a match unplaced). The dry-run path logs at DEBUG —
    it can fire on every confirm-page GET, and the structured entry
    in the returned report is the authoritative record either way.
    """
    log = logger.debug if dry_run else logger.warning
    log(
        "autoplace.unplaced match=%s reason=%s detail=%s dry_run=%s",
        match.pk,
        reason.value,
        detail,
        dry_run,
    )
    unplaced.append(Unplaced(match=match, reason=reason, detail=detail))


def _attempt_match(
    match: Match,
    state: SchedulingState,
    n_referees_per_match: int,
) -> PlannedPlacement | Unplaced:
    """Pure decision step for one match: try to find a candidate slot
    on any eligible venue and pick referees. Returns either a
    :class:`PlannedPlacement` (success) or an :class:`Unplaced` (with
    a structured reason). Does NOT mutate ``state`` or the database;
    callers are responsible for both.
    """
    if match.home_team_id is None or match.away_team_id is None:
        return Unplaced(match=match, reason=UnplacedReason.TEAMS_NOT_RESOLVED, detail={})

    candidates = _iter_candidates_for_match(match, state)
    if not candidates:
        return Unplaced(match=match, reason=UnplacedReason.NO_VALID_SLOT, detail={})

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


def _run(
    stage: Stage,
    *,
    n_referees_per_match: int,
    mode: Literal["fill", "reset"],
    persist: bool,
    actor: User | None,
) -> AutoplaceReport:
    """Shared core of autoplace_stage and predict_autoplace.

    When ``persist=True``: holds Stage / Match / Availability locks,
    runs the reset step if mode='reset', wraps the work in
    ``transaction.atomic`` + ``actor_context``, and persists each
    successful placement via :func:`_place_match`.

    When ``persist=False``: skips locks, transaction, actor context,
    and the reset step (always 'fill'). Each successful placement is
    recorded in-memory via :meth:`SchedulingState.add_placement` so
    later iterations see the proposed occupancy, but no DB writes
    happen.
    """
    from core.models import Stage
    from soccer.models import (
        Match,
        MatchReferee,
        RefereeAvailability,
        VenueAvailability,
    )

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

    def _do_work() -> AutoplaceReport:
        if persist and mode == "reset":
            MatchReferee.objects.filter(
                match__stage=stage, match__status=Match.Status.SCHEDULED
            ).delete()
            Match.objects.filter(stage=stage, status=Match.Status.SCHEDULED).update(
                scheduled_start=None, venue=None
            )

        state = _build_preload(stage)
        unplaced: list[Unplaced] = []
        placed: list[PlannedPlacement] = []
        placed_count = 0

        pending = list(
            Match.objects.filter(
                stage=stage,
                status=Match.Status.SCHEDULED,
                scheduled_start__isnull=True,
            )
            .select_related("stage__league__tournament", "home_team", "away_team")
            .order_by("sequence", "id")
        )

        for match in pending:
            outcome = _attempt_match(match, state, n_referees_per_match)
            if isinstance(outcome, Unplaced):
                _record_unplaced(
                    match,
                    outcome.reason,
                    outcome.detail,
                    unplaced,
                    dry_run=not persist,
                )
                continue
            if persist:
                _place_match(match, outcome.start, outcome.venue, outcome.assignments, state)
            else:
                duration = effective_match_duration(match)
                state.add_placement(
                    match=match,
                    start=outcome.start,
                    end=outcome.start + duration,
                    venue=outcome.venue,
                    referee_ids=[ref.id for ref, _role in outcome.assignments],
                )
            placed.append(outcome)
            placed_count += 1

        log(
            "autoplace.end stage=%s placed=%d unplaced=%d persist=%s",
            stage.pk,
            placed_count,
            len(unplaced),
            persist,
        )
        return AutoplaceReport(
            placed_count=placed_count,
            unplaced=unplaced,
            placed=placed,
        )

    if not persist:
        return _do_work()

    with transaction.atomic(), actor_context(actor):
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
        return _do_work()


def autoplace_stage(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
) -> AutoplaceReport:
    """Greedy auto-placer for a stage's unscheduled matches.

    See spec §5 (algorithm), §7 (locking), §10 (report shape).
    """
    from soccer.models import ScheduleTemplate

    if n_referees_per_match < 1:
        raise ValueError(f"n_referees_per_match must be >= 1, got {n_referees_per_match}")
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    try:
        template = stage.league.tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has no ScheduleTemplate; "
            "cannot auto-place. Check the post_save signal fired when the "
            "tournament was created (spec §5.2)."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")
    try:
        zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has invalid timezone "
            f"{stage.league.tournament.timezone!r}; cannot auto-place."
        ) from exc
    if mode not in ("fill", "reset"):
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")

    return _run(
        stage,
        n_referees_per_match=n_referees_per_match,
        mode=mode,
        persist=True,
        actor=actor,
    )


def predict_autoplace(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
) -> AutoplaceReport:
    """Dry-run of :func:`autoplace_stage`.

    Runs the same algorithm in memory and returns an
    :class:`AutoplaceReport` whose ``.placed`` list contains the
    proposed :class:`PlannedPlacement` for every match the algorithm
    would place, alongside the same ``.unplaced`` entries the real
    run would emit. Performs zero DB writes, no audit log entries,
    no transaction, no SELECT FOR UPDATE locks.

    Mode is implicitly ``"fill"``; dry-running ``"reset"`` would have
    to simulate the reset in memory and is unneeded for the
    confirm-page use case (#55).

    Validation mirrors :func:`autoplace_stage` so the host is told
    about misconfigured inputs at preview time, not just on POST.
    """
    from soccer.models import ScheduleTemplate

    if n_referees_per_match < 1:
        raise ValueError(f"n_referees_per_match must be >= 1, got {n_referees_per_match}")
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    try:
        template = stage.league.tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has no ScheduleTemplate; cannot auto-place."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")
    try:
        zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has invalid timezone "
            f"{stage.league.tournament.timezone!r}; cannot auto-place."
        ) from exc

    return _run(
        stage,
        n_referees_per_match=n_referees_per_match,
        mode="fill",
        persist=False,
        actor=None,
    )
