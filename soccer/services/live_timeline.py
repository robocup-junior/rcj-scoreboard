"""The timeline on the page of a match: the goals and periods that the referees' phones or a game
controller sent, and when the result was saved."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import Q

from soccer.models import LiveEvent, LiveState, Match
from soccer.models.live import CONTROLLER_KEY
from soccer.services.live_events import continued_runs, of_runs

_SHOWN = ("goal", "goal_removed", "stage_change", "takeover", "match_end")
_PERIODS = {
    "pre": "Back to before the start",
    "first_half": "First half",
    "half_time": "Half-time",
    "second_half": "Second half",
    "extra_time": "Extra time",
    "shootout": "Penalty shoot-out",
    "full_time": "Full time",
}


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
    team = match.home_team if event.data["side"] == "home" else match.away_team
    if event.type == "goal_removed":
        return f"Goal for {team} removed"
    # The phones mark only the goals of a no-show, a controller marks all of its goals.
    no_show = event.data["automatic"] and not event.from_controller
    return f"Goal for {team}" + (" because of a no-show" if no_show else "")


def clock(event) -> str:
    minutes, seconds = divmod(event.game_ms // 1000, 60)
    return f"{minutes}:{seconds:02d}"


def _text(event, match, phone):
    if event.type in ("goal", "goal_removed"):
        return goal_text(event, match)
    if event.type == "takeover":
        return f"Phone {phone} takes over"
    if event.type == "clock_start":
        return "Start"
    if event.type == "match_end":
        return "Ended early" if event.data.get("reason") == "ended_early" else "Full time"
    return _PERIODS[event.game_stage]


def timeline(match) -> list[Moment]:
    """The run that the live score follows and the runs it goes on with, by the senders' clocks.

    A game controller goes on with its match through every restart, which is a run of its own.
    """
    state = LiveState.objects.filter(match=match).first()
    if state is None:
        return []
    known = continued_runs(match=match)
    runs = [*reversed(known), (match.pk, state.key, state.run)]
    phones = {key: number for number, key in enumerate(dict.fromkeys(r[1] for r in runs), 1)}
    if state.source == LiveState.Source.CONTROLLER:
        followed, phones = Q(match=match, key__startswith=CONTROLLER_KEY), {}
    else:
        followed = of_runs(runs)
    events = LiveEvent.objects.filter(
        followed, Q(type__in=_SHOWN) | Q(type="clock_start", game_ms=0)
    )
    moments, started = [], False
    for event in events.defer("payload", "signature").order_by("at", "seq"):
        if event.type == "clock_start":
            if started:
                continue
            started = True
        is_goal = event.type in ("goal", "goal_removed")
        late = is_goal and event.seq > known.get((match.pk, event.key, event.run), event.seq)
        phone = phones.get(event.key)
        moments.append(
            Moment(
                at=event.at,
                text=_text(event, match, phone),
                home=event.home,
                away=event.away,
                clock=clock(event),
                phone=phone,
                arrived=event.received_at if late else None,
            )
        )
    if match.status == Match.Status.COMPLETED:
        moments.append(
            Moment(match.reported_at, "Result saved", match.home_goals, match.away_goals)
        )
    return sorted(moments, key=lambda moment: moment.at)
