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
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from soccer.models import SOCCER_LEAGUE_APP

if TYPE_CHECKING:
    from django.contrib.auth.models import User

    from core.models import Stage
    from soccer.models import Match, Referee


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


@dataclass(frozen=True)
class Unplaced:
    """A single match the algorithm could not place. See spec §10 for
    the detail-schema-per-reason table."""

    match: Match
    reason: UnplacedReason
    detail: dict = field(default_factory=dict)


@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]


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
    if n_referees_per_match < 1:
        raise ValueError(f"n_referees_per_match must be >= 1, got {n_referees_per_match}")
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    if not stage.league.tournament.schedule_template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")

    raise NotImplementedError("autoplace_stage body lands in later tasks")
