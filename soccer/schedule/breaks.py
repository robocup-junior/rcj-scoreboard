"""Lunch for teams and referees (#388): who has a free meal slot, and what to do when nobody can.

Pure functions over busy intervals, shared by auto-place and its report. The cascade for one
person on one day, with the day's lunch window and the slot length:

1. a free interval of at least one slot inside the window (``level`` 1);
2. otherwise the free interval of at least one slot, on their day (first start to last
   end), closest to the middle of that day (``level`` 2);
3. otherwise the shortest longest run of back-to-back matches they can end up with
   (``level`` 3: no free slot at all that day).

Lunch is soft: auto-place steers around it when it can and never refuses a match for it.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

Interval = tuple[datetime.datetime, datetime.datetime]


@dataclass(frozen=True)
class Lunch:
    level: int
    interval: Interval | None = None
    longest_run: datetime.timedelta | None = None

    @property
    def has_lunch(self) -> bool:
        """A proper meal slot: free inside the window."""
        return self.level == 1


def _merged(busy: list[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(busy):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def free_gaps(busy: list[Interval], within: Interval) -> list[Interval]:
    """The free intervals of ``within`` (clipped busy time removed), in time order."""
    lo, hi = within
    gaps = []
    cursor = lo
    for start, end in _merged([(max(s, lo), min(e, hi)) for s, e in busy if e > lo and s < hi]):
        if start > cursor:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < hi:
        gaps.append((cursor, hi))
    return gaps


def has_lunch(busy: list[Interval], window: Interval, slot: datetime.timedelta) -> bool:
    """A free interval of one slot or more inside the lunch window."""
    return any(end - start >= slot for start, end in free_gaps(busy, window))


def busy_on_day(busy: list[Interval], window: Interval) -> list[Interval]:
    """The busy intervals that touch the local calendar day of ``window``.

    Occupancy covers the whole tournament; without this the night between two days would
    count as a free interval "on their day".
    """
    tz = window[0].tzinfo
    day_start = datetime.datetime.combine(window[0].date(), datetime.time.min, tzinfo=tz)
    day_end = datetime.datetime.combine(
        window[0].date() + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz
    )
    return [(s, e) for s, e in busy if e > day_start and s < day_end]


def assess(busy: list[Interval], window: Interval, slot: datetime.timedelta) -> Lunch:
    """The cascade above for one person's busy intervals on the window's day."""
    busy = busy_on_day(busy, window)
    if has_lunch(busy, window, slot):
        gap = next(g for g in free_gaps(busy, window) if g[1] - g[0] >= slot)
        return Lunch(1, gap)
    merged = _merged(busy)
    if merged:
        day = (merged[0][0], merged[-1][1])
        middle = day[0] + (day[1] - day[0]) / 2
        gaps = [g for g in free_gaps(busy, day) if g[1] - g[0] >= slot]
        if gaps:
            best = min(gaps, key=lambda g: abs((g[0] + (g[1] - g[0]) / 2) - middle))
            return Lunch(2, best)
    longest = max((end - start for start, end in merged), default=datetime.timedelta(0))
    return Lunch(3, None, longest)


def keeps_lunch(
    busy: list[Interval], added: Interval, window: Interval, slot: datetime.timedelta
) -> bool:
    """True unless adding ``added`` takes away a lunch the person still had in the window."""
    if not has_lunch(busy, window, slot):
        return True
    return has_lunch([*busy, added], window, slot)
