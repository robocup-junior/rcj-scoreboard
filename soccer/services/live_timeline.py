"""The timeline on the page of a match: the goals and periods that the referees' phones sent, and
when the result was saved."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import Q

from soccer.models import LiveEvent, LiveState, Match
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
    team = match.home_team if event.data["side"] == "home" else match.away_team
    if event.type == "goal_removed":
        return f"Goal for {team} removed"
    return f"Goal for {team}" + (" because of a no-show" if event.data["automatic"] else "")


def clock(event) -> str:
    minutes, seconds = divmod(event.game_ms // 1000, 60)
    return f"{minutes}:{seconds:02d}"


def _text(event, match, phone):
    if event.type in ("goal", "goal_removed"):
        return goal_text(event, match)
    if event.type == "takeover":
        return f"Phone {phone} takes over"
    if event.type == "clock_start":
        return "Start" if phone == 1 else f"Phone {phone} starts"
    if event.type == "match_end":
        return "Ended early" if event.data["reason"] == "ended_early" else "Full time"
    return event.get_game_stage_display()


def timeline(match) -> list[Moment]:
    """The run that the live score follows, after the runs it replaced. Each in the order of its
    events, as a late goal belongs to its own phone."""
    state = LiveState.objects.filter(match=match).first()
    if state is None:
        return []
    known = replaced_runs(match=match)
    runs = [*reversed(known), (match.pk, state.key, state.run)]
    phones = {key: number for number, key in enumerate(dict.fromkeys(r[1] for r in runs), 1)}
    events = LiveEvent.objects.filter(
        of_runs(runs), Q(type__in=_SHOWN) | Q(type="clock_start", game_ms=0)
    ).defer("payload", "signature")
    moments, started = [], set()
    for event in sorted(events, key=lambda e: (runs.index((e.match_id, e.key, e.run)), e.seq)):
        if event.type == "clock_start":
            if event.run in started:
                continue
            started.add(event.run)
        is_goal = event.type in ("goal", "goal_removed")
        late = is_goal and event.seq > known.get((match.pk, event.key, event.run), event.seq)
        phone = phones[event.key]
        moments.append(
            Moment(
                at=event.server_at,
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
    return moments
