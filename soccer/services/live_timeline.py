"""The timeline on the page of a match: the goals and periods that the referees' phones or a game
controller sent, and when the result was saved."""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from operator import attrgetter

from django.db.models import Q

from soccer.models import LiveEvent, LiveState, Match
from soccer.models.live import CONTROLLER_KEY
from soccer.publish.snapshot import turned
from soccer.services.live_events import of_runs, replaced_runs

_SHOWN = ("goal", "goal_removed", "stage_change", "takeover", "match_end")


@dataclass
class Moment:
    at: datetime.datetime
    text: str
    home: int | None
    away: int | None
    clock: str = ""
    phone: int | None = None
    #: When a goal came that the phone which had taken over does not know about.
    arrived: datetime.datetime | None = None


def goal_text(event, match) -> str:
    playing = getattr(match, "live_state", None)
    side = f"{event.data['side']}_team"
    team = getattr(playing, side, None) or getattr(match, side)
    if event.type == "goal_removed":
        return f"Goal for {team} removed"
    return f"Goal for {team}" + (" because of a no-show" if event.data["automatic"] else "")


def clock(event) -> str:
    return _minutes(event.game_ms)


def _minutes(ms) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes}:{seconds:02d}"


def _text(event, match, phone):
    if event.type in ("goal", "goal_removed"):
        return goal_text(event, match)
    if event.type == "takeover":
        return f"Phone {phone} takes over"
    if event.type == "clock_start":
        return "Start" if phone in (None, 1) else f"Phone {phone} starts"
    if event.type == "match_end":
        return "Ended early" if event.data.get("reason") == "ended_early" else "Full time"
    return event.get_game_stage_display()


def timeline(match) -> list[Moment]:
    """The run that the live score follows, after the runs it replaced. Each in the order of its
    events, as a late goal belongs to its own phone.

    A game controller goes on with its match through every restart, which is a run of its own.
    """
    state = LiveState.objects.filter(match=match).select_related("home_team", "away_team").first()
    if state is None:
        return []
    match.live_state = state
    is_turned = turned(state.teams, (match.home_team_id, match.away_team_id))
    known, phones = {}, {}
    if state.source == LiveState.Source.CONTROLLER:
        followed, place = Q(match=match, key__startswith=CONTROLLER_KEY), attrgetter("pk")
    else:
        known = replaced_runs(match=match)
        runs = [*reversed(known), (match.pk, state.key, state.run)]
        phones = {key: number for number, key in enumerate(dict.fromkeys(r[1] for r in runs), 1)}
        followed = of_runs(runs)

        def place(event):
            return runs.index((event.match_id, event.key, event.run)), event.seq

    events = LiveEvent.objects.filter(
        followed, Q(type__in=_SHOWN) | Q(type="clock_start", game_ms=0)
    ).defer("payload", "signature")
    # A controller that sends only the time left (SSL).
    counts_down = not phones and not any(event.game_ms for event in events)
    moments, started = [], set()
    for event in sorted(events, key=place):
        if event.type == "clock_start":
            run = event.run if phones else None
            if run in started:
                continue
            started.add(run)
        is_goal = event.type in ("goal", "goal_removed")
        late = is_goal and event.seq > known.get((match.pk, event.key, event.run), event.seq)
        phone = phones.get(event.key)
        goals = (event.away, event.home) if is_turned else (event.home, event.away)
        moments.append(
            Moment(
                at=event.server_at,
                text=_text(event, match, phone),
                home=goals[0],
                away=goals[1],
                clock=(
                    f"{_minutes(event.remaining_ms or 0)} left" if counts_down else clock(event)
                ),
                phone=phone,
                arrived=event.received_at if late else None,
            )
        )
    if match.status == Match.Status.COMPLETED:
        moments.append(
            Moment(match.reported_at, "Result saved", match.home_goals, match.away_goals)
        )
    return moments
