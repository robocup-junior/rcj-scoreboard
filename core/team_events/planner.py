"""Where the events of the Add events screen go (P-C16; E section 3). Pure functions over busy
spans: no database, no browser, so they are unit-tested directly.

Three ways to place events, one per "When" choice:

* ``place_once``: one item, at the drag or at the day's first open hour;
* ``place_instances``: N items at the same time on consecutive tournament days; when N exceeds
  the days the rest follow on the last day, one after the other;
* ``place_per_team``: one slot per team, back to back, each at the first 5-minute-aligned start
  where the team is free (a transition time clear of its other items) and the table or place is
  free of the slots already placed. With several tables, slots alternate across them, so two
  run side by side.

Every function returns plain tuples the caller turns into proposed items; the proposed items
can then be dragged and resized by hand.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

Span = tuple[datetime.datetime, datetime.datetime]

ALIGN_MINUTES = 5
#: How far ahead a slot is searched for before giving up (it is then placed at the cursor).
HORIZON = datetime.timedelta(days=2)
DEFAULT_LENGTH = datetime.timedelta(minutes=60)


@dataclass(frozen=True)
class Slot:
    """A placed item. ``team`` and ``resource`` (a location id, or ``None`` for no location) only
    for per-team slots."""

    start: datetime.datetime
    end: datetime.datetime
    team: int | None = None
    resource: object = None
    index: int = 0


def align_up(moment: datetime.datetime, minutes: int = ALIGN_MINUTES) -> datetime.datetime:
    """``moment`` rounded up to the next multiple of ``minutes`` of the hour."""
    base = moment.replace(second=0, microsecond=0)
    extra = (-(base.minute % minutes)) % minutes
    if extra == 0 and moment > base:
        extra = minutes
    return base + datetime.timedelta(minutes=extra)


def _overlaps(a: Span, b: Span, pad: datetime.timedelta = datetime.timedelta()) -> bool:
    """Do ``a`` and ``b`` overlap once ``b`` is widened by ``pad`` on both sides?"""
    return a[0] < b[1] + pad and b[0] - pad < a[1]


def place_once(
    day_first_open: datetime.datetime,
    length: datetime.timedelta = DEFAULT_LENGTH,
    *,
    drag_start: datetime.datetime | None = None,
) -> list[Slot]:
    """One item: where it was dragged, else at the day's first open hour."""
    start = drag_start or day_first_open
    return [Slot(start, start + length)]


def place_instances(
    days: Sequence[datetime.date],
    instances: int,
    length: datetime.timedelta,
    *,
    start_time: datetime.time,
    tz: datetime.tzinfo,
) -> list[Slot]:
    """``instances`` items, the same start time on consecutive tournament days (first day
    first). Beyond the last day the rest follow it one after the other."""
    if instances < 1 or not days:
        return []
    out: list[Slot] = []
    for i in range(instances):
        if i < len(days):
            start = datetime.datetime.combine(days[i], start_time, tzinfo=tz)
        else:
            start = out[-1].end
        out.append(Slot(start, start + length, index=i))
    return out


def _team_free(team_busy: Iterable[Span], span: Span, transition: datetime.timedelta) -> bool:
    return not any(_overlaps(span, busy, transition) for busy in team_busy)


def place_per_team(
    teams: Sequence[int],
    length: datetime.timedelta,
    *,
    start: datetime.datetime,
    resources: Sequence[object] = (None,),
    busy_by_team: dict[int, list[Span]] | None = None,
    occupied: dict[object, list[Span]] | None = None,
    transition: datetime.timedelta = datetime.timedelta(minutes=15),
) -> list[Slot]:
    """One slot per team, in the order given (league order, then name).

    The cursor starts at ``start``. For each team, on each location in ``resources`` the
    first aligned start at or after the cursor where the team is free (``transition`` clear of
    every busy span of its own) and the resource is free of what is ``occupied`` there and of
    the slots already placed; the team takes the earliest, ties going to the resource that
    comes next in turn, so several tables run side by side. The cursor then moves to that
    start. A team that finds no start within ``HORIZON`` is placed at the cursor.
    """
    busy_by_team = busy_by_team or {}
    taken: dict[object, list[Span]] = {r: list(spans) for r, spans in (occupied or {}).items()}
    for r in resources:
        taken.setdefault(r, [])
    cursor = align_up(start)
    out: list[Slot] = []
    step = datetime.timedelta(minutes=ALIGN_MINUTES)
    for index, team in enumerate(teams):
        best: tuple[datetime.datetime, int, object] | None = None
        order = [(index + k) % len(resources) for k in range(len(resources))]
        for rank, ri in enumerate(order):
            resource = resources[ri]
            moment = cursor
            found = None
            while moment <= cursor + HORIZON:
                span = (moment, moment + length)
                if _team_free(busy_by_team.get(team, ()), span, transition) and not any(
                    _overlaps(span, other) for other in taken[resource]
                ):
                    found = moment
                    break
                moment += step
            if found is not None and (best is None or (found, rank) < (best[0], best[1])):
                best = (found, rank, resource)
        if best is None:
            best = (cursor, 0, resources[order[0]])
        moment, _, resource = best
        slot = Slot(moment, moment + length, team=team, resource=resource, index=index)
        taken[resource].append((slot.start, slot.end))
        out.append(slot)
        cursor = moment
    return out
