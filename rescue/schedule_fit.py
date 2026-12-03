"""The calendar's say in the Rescue schedule generator: where a slot of runs may start.

Reads the tournament once through the readers every other scheduler shares: busy spans of teams
and fields (``core.team_events.plan._busy``: games, runs, calendar items), the league's Avoid
calendar items (``core.team_events.service.labelled_events``) and the fields' hours
(``core.calendar.hours.TournamentHours``). Returns the ``fit`` callable
``rescue.schedule_generator.generate_schedule`` calls once per start time.
"""

from __future__ import annotations

import zoneinfo
from datetime import datetime, time, timedelta

from core.calendar.hours import TournamentHours, tournament_days
from core.team_events.models import AVOID
from core.team_events.plan import _busy
from core.team_events.planner import align_up
from core.team_events.service import labelled_events


def calendar_fit(stage, teams, fields):
    """``fit(start, length, pairs)`` for ``stage``: the earliest start at or after ``start``
    where every ``(team name, field name)`` of ``pairs`` is free for ``length``: the field open
    (a field with no hours on any day is not limited), no Avoid item, no busy span."""
    league = stage.league
    tournament = league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    days = tournament_days(tournament)
    end_of_days = datetime.combine(days[-1] + timedelta(days=1), time(), tzinfo=tz)
    team_by_name = {t.name: t for t in teams}
    field_by_name = {f.name: f for f in fields}
    team_busy, field_busy = _busy(
        tournament, [t.pk for t in team_by_name.values()], [f.pk for f in field_by_name.values()]
    )
    avoid = [
        (event.starts_at, event.ends_at)
        for event, league_id in labelled_events(tournament, AVOID)
        if league_id in (None, league.pk)
    ]
    hours = TournamentHours(tournament, list(field_by_name.values()))
    open_windows = {}  # field id -> sorted aware windows; absent: not limited
    for f in field_by_name.values():
        if any(hours.decided(f, d) or hours.windows(f, d) for d in days):
            open_windows[f.pk] = sorted(
                (datetime.combine(d, a, tzinfo=tz), datetime.combine(d, b, tzinfo=tz))
                for d in days
                for a, b in hours.placement(f, league, d)
            )

    def blocked_until(start, end, pairs):
        """The later start the first blocker forces, or ``None`` when the slot fits."""
        for span_start, span_end in avoid:
            if span_start < end and start < span_end:
                return span_end
        for team_name, field_name in pairs:
            team, field = team_by_name[team_name], field_by_name[field_name]
            for span_start, span_end in team_busy.get(team.pk, []) + field_busy.get(field.pk, []):
                if span_start < end and start < span_end:
                    return span_end
            if field.pk in open_windows:
                windows = open_windows[field.pk]
                if not any(ws <= start and end <= we for ws, we in windows):
                    return min((ws for ws, _ in windows if ws > start), default=end_of_days)
        return None

    def fit(start, length, pairs):
        candidate = start  # a free slot keeps its time: a round's runs stay back to back
        while candidate < end_of_days:
            later = blocked_until(candidate, candidate + length, pairs)
            if later is None:
                return candidate
            candidate = align_up(later, 5)  # pushed past a blocker: its end, on 5 minutes
        raise ValueError(
            "The runs do not fit before the end of the tournament: "
            f"no free time for {len(pairs)} run(s) of {int(length.total_seconds() // 60)} minutes "
            f"from {start.astimezone(tz):%a %d %b %H:%M}."
        )

    return fit
