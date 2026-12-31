"""Matches whose live score dropped out: somebody reported them, they are not over, and nothing
comes any more.

A phone sends every 2 or 3 seconds, also while the clock stands, and tries again at most 45
seconds after an outage. In the break a referee may lock the phone, so that counts only once the
break is over. A game controller sends every 10 seconds from before the start on, in the break too.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from soccer.models import LiveState, Match
from soccer.services.live_push import FOLLOWED_FOR

SILENCE = datetime.timedelta(seconds=60)


def silent_since(state: LiveState) -> datetime.datetime:
    """The last update, or the end of the break in which a phone sent it. If the clock of the break
    stands, nobody knows its end: the time that is left on it counts, or it would never be
    reported. A controller's time left says nothing about the break."""
    if state.game_stage != LiveState.Stage.HALF_TIME or state.source != LiveState.Source.PHONE:
        return state.last_seen
    break_ends = state.as_of + datetime.timedelta(milliseconds=state.remaining_ms)
    return max(state.last_seen, break_ends)


def dropped_out(tournament, now) -> list[LiveState]:
    """The live states of these matches, the longest silent first, whoever plays in them. After
    ``FOLLOWED_FOR`` nobody waits for them any more."""
    silent = (
        LiveState.objects.filter(
            match__stage__league__tournament=tournament,
            match__status=Match.Status.SCHEDULED,
            last_seen__lt=now - SILENCE,
            last_seen__gt=now - FOLLOWED_FOR,
        )
        .exclude(game_stage__in=(LiveState.Stage.PRE, LiveState.Stage.FULL_TIME))
        .select_related("match__stage__league", "match__field", "home_team", "away_team")
        .order_by("last_seen")
    )
    return [state for state in silent if silent_since(state) < now - SILENCE]


def keys(tournament) -> list[str]:
    return [key(state) for state in dropped_out(tournament, timezone.now())]


def key(state: LiveState) -> str:
    """With the time: a second drop-out of the match is a new one."""
    return f"live_dropout:{state.match_id}:{state.last_seen.timestamp():.0f}"
