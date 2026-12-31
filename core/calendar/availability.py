"""Painting playing times (#370): pure interval helpers for one table on one day.

Table windows use naive wall-clock ``datetime.time`` values. The merge helper also joins
windows with absolute datetime bounds. Nothing here touches the database.
"""

from __future__ import annotations

import datetime
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field

AVAILABLE = "available"
UNAVAILABLE = "unavailable"
MODES = (AVAILABLE, UNAVAILABLE)

Window = tuple[datetime.time, datetime.time]


def merge[Point: (datetime.time, datetime.datetime, int)](
    windows: Iterable[tuple[Point, Point]],
) -> list[tuple[Point, Point]]:
    """Sorted windows with overlapping or touching ones joined."""
    merged: list[tuple[Point, Point]] = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def covers[Point: (datetime.time, datetime.datetime, int)](
    windows: Iterable[tuple[Point, Point]], start: Point, end: Point
) -> bool:
    """Whether ``windows`` together hold all of ``start`` to ``end``. Touching windows count as
    one. The one rule for a referee's hours and a match."""
    reach = start
    for w_start, w_end in sorted(windows):
        if w_start > reach:
            return False
        if w_end >= end:
            return True
        reach = max(reach, w_end)
    return False


def paint[Point: (datetime.time, datetime.datetime, int)](
    windows: Iterable[tuple[Point, Point]], *, start: Point, end: Point, mode: str
) -> list[tuple[Point, Point]]:
    """``windows`` after painting ``[start, end)`` available (join) or unavailable (cut out)."""
    if mode not in MODES:
        raise ValueError(mode)
    if end <= start:
        raise ValueError("end must be after start")
    if mode == AVAILABLE:
        return merge([*windows, (start, end)])
    result: list[tuple[Point, Point]] = []
    for w_start, w_end in merge(windows):
        if w_end <= start or w_start >= end:
            result.append((w_start, w_end))
            continue
        if w_start < start:
            result.append((w_start, start))
        if w_end > end:
            result.append((end, w_end))
    return result


def intersect_windows(a, b) -> list[Window]:
    """The parts where both lists of windows are open."""
    out: list[Window] = []
    for a_start, a_end in merge(a):
        for b_start, b_end in merge(b):
            start, end = max(a_start, b_start), min(a_end, b_end)
            if start < end:
                out.append((start, end))
    return merge(out)


@dataclass
class Diff:
    create: list[Window] = field(default_factory=list)
    update: list[tuple[object, Window]] = field(default_factory=list)  # (row, new window)
    delete: list[object] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.create or self.update or self.delete)


def diff(rows, new: list[Window]) -> Diff:
    """What turns ``rows`` (objects with ``starts_at``/``ends_at``) into ``new``.

    A row that already holds a wanted window stays untouched; the rest are reused in time
    order (so a stretched window is an update, not a delete and a create).
    """
    wanted = list(new)
    left = []
    for row in sorted(rows, key=lambda r: (r.starts_at, r.ends_at)):
        window = (row.starts_at, row.ends_at)
        if window in wanted:
            wanted.remove(window)
        else:
            left.append(row)
    result = Diff()
    for row, window in zip(left, wanted, strict=False):
        result.update.append((row, window))
    result.create = wanted[len(left) :]
    result.delete = left[len(wanted) :]
    return result


def apply_day_windows(field, day: datetime.date, rows, windows, *, model) -> None:
    """Apply ``diff(rows, windows)`` to ``field`` on ``day`` row-by-row for auditlog."""
    plan = diff(rows, windows)
    for row in plan.delete:
        row.delete()
    for row, (start, end) in plan.update:
        row.starts_at = start
        row.ends_at = end
        row.save(update_fields=["starts_at", "ends_at"])
    for start, end in plan.create:
        model.objects.create(field=field, date=day, starts_at=start, ends_at=end)


def digest(rows) -> str:
    """A stable hash of a table's windows (date, start, end), whatever order they come in."""
    parts = sorted(
        f"{r.date.isoformat()}|{r.starts_at:%H:%M:%S}|{r.ends_at:%H:%M:%S}" for r in rows
    )
    return hashlib.sha1("\n".join(parts).encode(), usedforsecurity=False).hexdigest()[:16]
