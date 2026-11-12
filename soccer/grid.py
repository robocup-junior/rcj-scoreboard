"""The slot grid: the start times auto-place may use on one league's playing day.

Pure helpers, no database access. A league's day has an anchor (the first slot) and
a step (the league's slot length); start times are ``anchor + k * step``.
"""

import datetime
from dataclasses import dataclass


@dataclass(frozen=True)
class Block:
    """A blocked period on one day, as aware datetimes. ``league_id`` None applies to everyone."""

    name: str
    league_id: int | None
    start: datetime.datetime
    end: datetime.datetime
    grid_after: str  # "restart", "keep" or "custom"
    custom_start: datetime.datetime | None = None
    id: int | None = None

    def applies_to(self, league_id) -> bool:
        return self.league_id is None or self.league_id == league_id

    def overlaps(self, start: datetime.datetime, end: datetime.datetime) -> bool:
        return not (end <= self.start or start >= self.end)


@dataclass(frozen=True)
class Grid:
    """``anchor + k * step``, with each block deciding where the points continue after it.

    ``restart``: the next point is the block's end, then every step. ``custom``: the next
    point is the block's ``custom_start``. ``keep``: the points carry on as if the block was
    not there. The grid does not skip over a block on its own; a placement that overlaps one
    is refused where the placement is checked, and a refused start moves to the block's end.
    """

    anchor: datetime.datetime
    step: datetime.timedelta
    blocks: tuple[Block, ...] = ()

    def _segments(self):
        """``[(first moment the segment can hold, its anchor)]`` in time order."""
        segments = [(None, self.anchor)]
        for block in sorted(self.blocks, key=lambda b: b.end):
            if block.end <= self.anchor or block.grid_after == "keep":
                continue
            restart = block.custom_start if block.grid_after == "custom" else block.end
            segments.append((block.end, max(restart, block.end)))
        return segments

    def snap_up(self, moment: datetime.datetime) -> datetime.datetime:
        """The first grid point at or after ``moment`` (never earlier than the anchor)."""
        segments = self._segments()
        for index, (seg_start, anchor) in enumerate(segments):
            following = segments[index + 1][0] if index + 1 < len(segments) else None
            if following is not None and moment >= following:
                continue
            low = moment if seg_start is None else max(moment, seg_start)
            steps = max(0, -((anchor - low) // self.step))  # ceiling division
            point = anchor + steps * self.step
            if following is None or point < following:
                return point
            moment = following
        raise AssertionError("unreachable: the last segment is open-ended")

    def points(self, start: datetime.datetime, end: datetime.datetime):
        """Grid points ``p`` with ``start <= p < end``."""
        point = self.snap_up(start)
        while point < end:
            yield point
            point = self.snap_up(point + datetime.timedelta(microseconds=1))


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
