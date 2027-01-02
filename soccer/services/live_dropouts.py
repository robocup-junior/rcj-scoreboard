"""Matches whose live score dropped out: somebody reported them, they are not over, and nothing
comes any more.

A phone sends every 2 or 3 seconds, also while the clock stands, and tries again at most 45
seconds after an outage. In the break a referee may lock the phone, so that counts only once the
break is over. A game controller sends every 10 seconds from before the start on, in the break too.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.setup.todo_rules import RESULTS, TodoKind, TodoRules
from soccer.models import LiveState, Match
from soccer.services.live_push import FOLLOWED_FOR

#: Among the kinds of ``soccer.results.todo``.
KIND = TodoKind(
    "live_dropout",
    "The live score of a match stopped",
    RESULTS,
    after_s=60,
    lowest=45,
    highest=900,
    unit="the last update",
    help="A phone tries again within 45 seconds after an outage, so a shorter time would raise "
    "false alarms.",
    urgent=True,
)


def silent_since(state: LiveState) -> datetime.datetime:
    """The last update, or the end of the break in which a phone sent it. If the clock of the break
    stands, nobody knows its end: the time that is left on it counts, or it would never be
    reported. A controller's time left says nothing about the break."""
    if state.game_stage != LiveState.Stage.HALF_TIME or state.source != LiveState.Source.PHONE:
        return state.last_seen
    break_ends = state.as_of + datetime.timedelta(milliseconds=state.remaining_ms)
    return max(state.last_seen, break_ends)


def todo_after(league, rules: TodoRules) -> datetime.timedelta | None:
    """How long a match of ``league`` is silent before that is a to-do; None: it never is."""
    return rules.after(KIND.step, league) if rules.on(KIND.step, league) else None


def dropped_out(tournament, now, rules: TodoRules | None = None) -> list[LiveState]:
    """The live states of these matches, the longest silent first, whoever plays in them, each
    with ``due``: since when it is a to-do. After ``FOLLOWED_FOR`` nobody waits for them any
    more."""
    rules = rules or TodoRules.load(tournament)
    silent = (
        LiveState.objects.filter(
            match__stage__league__tournament=tournament,
            match__status=Match.Status.SCHEDULED,
            last_seen__lt=now - datetime.timedelta(seconds=KIND.lowest),
            last_seen__gt=now - FOLLOWED_FOR,
        )
        .exclude(game_stage__in=(LiveState.Stage.PRE, LiveState.Stage.FULL_TIME))
        .select_related("match__stage__league", "match__field", "home_team", "away_team")
        .order_by("last_seen")
    )
    found = []
    for state in silent:
        after = todo_after(state.match.stage.league, rules)
        if after is not None:
            state.due = silent_since(state) + after
            if state.due < now:
                found.append(state)
    return found


def shown(tournament) -> list[str]:
    """What these to-dos say, for an open page that asks whether it is still current: the teams
    and the time until the to-do can change while the match stays silent."""
    return [
        f"{key(state)}:{state.home_team_id}:{state.away_team_id}:{state.due.timestamp():.0f}"
        for state in dropped_out(tournament, timezone.now())
    ]


def key(state: LiveState) -> str:
    """With the time: a second drop-out of the match is a new one."""
    return f"live_dropout:{state.match_id}:{state.last_seen.timestamp():.0f}"
