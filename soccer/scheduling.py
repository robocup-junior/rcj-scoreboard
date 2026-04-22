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
from typing import TYPE_CHECKING

if TYPE_CHECKING:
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
