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
    from soccer.models import Match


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
