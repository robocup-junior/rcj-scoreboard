"""The slot grid: the start times auto-place may use on one league's playing day.

Pure helpers, no database access. A league's day has an anchor (the first slot) and
a step (the league's slot length); start times are ``anchor + k * step``.
"""

import datetime
from dataclasses import dataclass


@dataclass(frozen=True)
class Grid:
    anchor: datetime.datetime
    step: datetime.timedelta

    def snap_up(self, moment: datetime.datetime) -> datetime.datetime:
        """The first grid point at or after ``moment`` (never earlier than the anchor)."""
        if moment <= self.anchor:
            return self.anchor
        steps = -((self.anchor - moment) // self.step)  # ceiling division
        return self.anchor + steps * self.step

    def points(self, start: datetime.datetime, end: datetime.datetime):
        """Grid points ``p`` with ``start <= p < end``."""
        point = self.snap_up(start)
        while point < end:
            yield point
            point += self.step


def resolve_anchor(
    *,
    league_anchor: datetime.time | None,
    tournament_anchor: datetime.time | None,
    window_starts: list[datetime.time],
) -> datetime.time | None:
    """The league's own start, else the tournament's, else the earliest field opening."""
    if league_anchor is not None:
        return league_anchor
    if tournament_anchor is not None:
        return tournament_anchor
    return min(window_starts, default=None)


def is_five_minute_mark(moment: datetime.datetime) -> bool:
    """Whether a local wall-clock time sits on a whole 5 minutes (zones with half-hour offsets too)."""
    return moment.minute % 5 == 0 and moment.second == 0 and moment.microsecond == 0
