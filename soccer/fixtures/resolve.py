"""Placeholder resolution service — spec §10.5, issue #24.

Propagates a terminal feeder match's winner / loser into scheduled
dependent matches in the same tournament whose ``home_placeholder``
/ ``away_placeholder`` references the feeder's code. Called inside
the caller's transaction (result-submission #35, reopen endpoint
#29). Not a post_save signal.

See docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md.
"""

from __future__ import annotations

import logging

from soccer.models import Match

logger = logging.getLogger(__name__)


# Module-private grammar constants. Must stay in sync with the
# literals emitted by soccer/fixtures/single_elim.py
# (_winner_placeholder + the bronze-match builder). v1 has no non-SE
# extension planned; promote to a shared helper if a third consumer
# or non-SE variant lands.
_WINNER_PREFIX = "Winner of "
_RUNNERUP_PREFIX = "Runner-up of "


def resolve_downstream_placeholders(match, *, actor=None):
    """Propagate ``match``'s state to every scheduled dependent in
    the same tournament whose placeholder references ``match.code``.

    See the design doc for the full contract. TODO: implement.
    """
    return 0


def _winner_loser(match):
    """Return ``(winner, loser)`` for a terminal feeder.

    ``(None, None)`` for:
      - scheduled matches (reopen path — downstream slots clear)
      - cancelled matches (no result)
      - completed matches with tied goals (validator should have
        blocked them; defensive branch for bulk-update paths)

    Goals-first for ``completed`` (match-result policy). Points-first
    for ``forfeited`` / ``withdrawn_forfeit`` (canonical
    ``(points_win, 0)`` pair identifies the awarded side).

    ``is_bye=True`` rows are not produced as SE feeders by the #23
    generator (byes pre-fill real teams into the next round), but
    the helper returns ``(home_team, None)`` defensively so a
    manual/data-import path that produces such a row does not crash.
    """
    if match.is_bye:
        return match.home_team, None

    if match.status == Match.Status.COMPLETED:
        if match.home_goals is None or match.away_goals is None:
            return None, None
        if match.home_goals > match.away_goals:
            return match.home_team, match.away_team
        if match.home_goals < match.away_goals:
            return match.away_team, match.home_team
        return None, None

    if match.status in (
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    ):
        if match.home_points is None or match.away_points is None:
            return None, None
        if match.home_points > match.away_points:
            return match.home_team, match.away_team
        if match.home_points < match.away_points:
            return match.away_team, match.home_team
        return None, None  # tied forfeit points unreachable via validation

    return None, None
