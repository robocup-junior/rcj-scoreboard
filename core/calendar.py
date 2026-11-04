"""The event calendar's row and source layer (#370).

One calendar for the whole event, derived on read: nothing here is stored. A *provider*
turns some part of the event into ``CalItem`` rows and ``Lane`` columns; ``build_calendar``
asks every registered provider, then places the items on a shared grid of 5-minute rows,
one column per (day, lane).

**The seam.** A source of calendar rows (soccer matches, rescue runs, team events from
#435, imported iCal blocks from #411, ...) plugs in with ``register(provider)``, usually
from its app's ``AppConfig.ready``. A provider has a ``key`` and two methods::

    def lanes(self, ctx) -> list[Lane]       # the columns it owns (may be empty)
    def items(self, ctx) -> list[CalItem]    # its rows, as aware datetimes

``ctx`` (``CalendarContext``) carries the tournament, its time zone, the days shown, the
view (``week`` or ``day``), the caller's ``staff`` snapshot and the leagues the caller may
see. A provider must only emit what the caller may see (hold ``Cap.SCHEDULE_VIEW`` in the
league, or the provider's own rule) and must run a fixed number of queries whatever the
number of leagues, tables and days. ``ctx.cache`` lets a provider share work between its
``lanes`` and ``items`` calls. A provider may add ``ctx.notes`` (text, url) lines that the
page shows above the grid, e.g. "12 matches have no time yet".

A row with ``lane="*"`` spans every column of its day (a ceremony, lunch). Any other lane
key names one of the lanes the providers returned; a row for a lane that is not shown
that day is dropped. ``kind`` picks the CSS class (``cal-<kind>``); unknown kinds render
as a plain card, so a provider can introduce its own.

Time is local wall-clock in ``tournament.timezone``. A row's start and span are counted in
local 5-minute steps, so an item that straddles a DST change keeps its wall-clock extent.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlencode

from django.urls import reverse

from core.models import EventBlock
from core.roles import Cap

STEP_MINUTES = 5
ALL_LANES = "*"
DEFAULT_OPEN = datetime.time(8)
DEFAULT_CLOSE = datetime.time(18)


@dataclass(frozen=True)
class CalItem:
    """One row on the calendar. ``start`` and ``end`` are aware datetimes."""

    kind: str  # block | lunch | info | window | match | pending | run | band | ...
    lane: str  # a Lane.key, or ALL_LANES
    start: datetime.datetime
    end: datetime.datetime
    label: str
    detail: str = ""
    url: str | None = None
    state: str = ""  # a provider's own modifier: scheduled | done | flagged | ...
    reasons: tuple[str, ...] = ()
    source: str = ""  # the provider's key
    obj_id: int | None = None


@dataclass(frozen=True)
class Lane:
    """One column per day. ``always`` shows it on every day, even an empty one."""

    key: str
    label: str
    group: str = ""
    badge: str = ""
    always: bool = False
    windowed: bool = False  # shaded as closed except where a "window" row says it is open


@dataclass
class CalendarContext:
    tournament: object
    tz: zoneinfo.ZoneInfo
    view: str  # "week" or "day"
    dates: list[datetime.date]
    staff: object
    leagues: list  # leagues the caller may see the schedule of, after the league filter
    league_filter: object | None = None
    paint: object | None = None  # a table whose playing times are being painted
    pick: object | None = None  # a match being placed: providers offer slots for it
    after_place: str = ""  # the page to come back to after a slot is chosen
    return_to: str = ""  # this page's own URL, for links that come back to it
    stage: object | None = None
    cache: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    def leagues_of(self, league_type: str) -> list:
        return [league for league in self.leagues if league.league_type == league_type]

    def day_bounds(self, day):
        start = datetime.datetime.combine(day, datetime.time(), tzinfo=self.tz)
        end = datetime.datetime.combine(
            day + datetime.timedelta(days=1), datetime.time(), tzinfo=self.tz
        )
        return start, end

    def local(self, moment: datetime.datetime) -> datetime.datetime:
        return moment.astimezone(self.tz)

    def at(self, day, time: datetime.time) -> datetime.datetime:
        return datetime.datetime.combine(day, time, tzinfo=self.tz)


class CalendarProvider(Protocol):
    key: str

    def lanes(self, ctx: CalendarContext) -> list[Lane]: ...

    def items(self, ctx: CalendarContext) -> list[CalItem]: ...


_PROVIDERS: dict[str, CalendarProvider] = {}


def register(provider: CalendarProvider) -> None:
    """Add a source of calendar rows. Registering the same key again replaces it."""
    _PROVIDERS[provider.key] = provider


def providers() -> list[CalendarProvider]:
    return list(_PROVIDERS.values())


@dataclass(frozen=True)
class Column:
    index: int
    day: datetime.date
    lane: Lane


@dataclass(frozen=True)
class DayHead:
    day: datetime.date
    col: int  # 1-based CSS grid column
    span: int


@dataclass(frozen=True)
class Placed:
    item: CalItem
    col: int  # 1-based CSS grid column (the time ruler is column 1)
    col_span: int
    row: int  # 1-based CSS grid row inside the body
    row_span: int
    start_label: str
    end_label: str
    lane_label: str = ""


@dataclass(frozen=True)
class Tick:
    row: int
    label: str
    hour: bool
    end_label: str = ""  # an hour later, to pre-fill a block started at this tick


@dataclass
class CalGrid:
    first: datetime.time
    rows: int
    columns: list[Column]
    day_heads: list[DayHead]
    placed: list[Placed]
    ticks: list[Tick]
    notes: list

    @property
    def empty(self) -> bool:
        return not any(p.item.kind not in ("window",) for p in self.placed)


class BlockProvider:
    """Event blocks: ceremonies, lunch, photos and notes. Shown to anyone on the page."""

    key = "blocks"

    def lanes(self, ctx):
        return []

    @staticmethod
    def can_edit(ctx, block) -> bool:
        """The same rule as the block list: hosts change global blocks, a league's
        schedule editors change that league's."""
        leagues = list(block.leagues.all())
        if not leagues:
            return Cap.TOURNAMENT_SETTINGS in ctx.staff.caps()
        return all(Cap.SCHEDULE_EDIT in ctx.staff.caps(league) for league in leagues)

    def _edit_url(self, ctx, block):
        if not self.can_edit(ctx, block) or ctx.tournament.is_archived:
            return None
        url = reverse(
            "tournament:event_block_edit", kwargs={"slug": ctx.tournament.slug, "pk": block.pk}
        )
        return f"{url}?{urlencode({'next': ctx.return_to})}" if ctx.return_to else url

    def items(self, ctx):
        blocks = ctx.tournament.event_blocks.filter(date__in=ctx.dates).prefetch_related("leagues")
        items = []
        for block in blocks:
            # A league filter hides the blocks of the other leagues, never the global ones.
            if ctx.league_filter is not None and not block.applies_to(ctx.league_filter.pk):
                continue
            leagues = sorted(block.leagues.all(), key=lambda lg: lg.abbrev)
            label = (
                f"{block.name} · {', '.join(lg.abbrev for lg in leagues)}"
                if leagues
                else block.name
            )
            items.append(
                CalItem(
                    kind=block.kind,
                    lane=ALL_LANES,
                    start=ctx.at(block.date, block.starts_at),
                    end=ctx.at(block.date, block.ends_at),
                    label=label,
                    detail=_block_detail(block),
                    url=self._edit_url(ctx, block),
                    source=self.key,
                    obj_id=block.pk,
                    state="scoped" if block.league_ids else "",
                )
            )
        return items


def _block_detail(block) -> str:
    kinds = {
        EventBlock.Kind.BLOCKED: "Blocked period: nothing is placed automatically",
        EventBlock.Kind.LUNCH: "Lunch window",
        EventBlock.Kind.INFO: "Note",
        EventBlock.Kind.SOFT: "Soft block (a time to avoid): placing here by hand asks you to confirm",
    }
    return kinds.get(block.kind, "")


def _clip(ctx, item: CalItem, day):
    """The item's local ``(start, end)`` within ``day``, or None if it misses the day."""
    day_start, day_end = ctx.day_bounds(day)
    start, end = ctx.local(item.start), ctx.local(item.end)
    if end <= day_start or start >= day_end:
        return None
    return max(start, day_start), min(end, day_end)


def _minutes(moment: datetime.datetime) -> int:
    return moment.hour * 60 + moment.minute


def _end_minutes(start: datetime.datetime, end: datetime.datetime) -> int:
    """Minutes since midnight of ``start``'s day; a clip ending at midnight counts as 24:00."""
    return 24 * 60 if end.date() > start.date() else _minutes(end)


def build_calendar(ctx: CalendarContext, *, only=None) -> CalGrid:
    """``only``: a list of providers to ask instead of the registered ones (tests)."""
    lanes: list[Lane] = []
    seen = set()
    items: list[CalItem] = []
    for provider in providers() if only is None else only:
        for lane in provider.lanes(ctx):
            if lane.key not in seen:
                seen.add(lane.key)
                lanes.append(lane)
        items.extend(provider.items(ctx))
    lane_keys = {lane.key for lane in lanes}

    # Clip every item to the days shown.
    per_day: dict[datetime.date, list[tuple[CalItem, datetime.datetime, datetime.datetime]]] = {
        day: [] for day in ctx.dates
    }
    for item in items:
        if item.lane != ALL_LANES and item.lane not in lane_keys:
            continue
        for day in ctx.dates:
            clipped = _clip(ctx, item, day)
            if clipped:
                per_day[day].append((item, *clipped))

    # One shared row range, padded to whole hours.
    low = high = None
    for rows in per_day.values():
        for _item, start, end in rows:
            low = _minutes(start) if low is None else min(low, _minutes(start))
            end_minutes = _end_minutes(start, end)
            high = end_minutes if high is None else max(high, end_minutes)
    if low is None:
        low, high = DEFAULT_OPEN.hour * 60, DEFAULT_CLOSE.hour * 60
    first_minutes = (low // 60) * 60
    last_minutes = min(24 * 60, -(-high // 60) * 60)
    if last_minutes - first_minutes < 60:
        last_minutes = first_minutes + 60
    rows_total = (last_minutes - first_minutes) // STEP_MINUTES
    first = datetime.time(first_minutes // 60, first_minutes % 60)

    # Columns: every lane shown on a day. A day that shows none keeps one placeholder.
    columns: list[Column] = []
    day_heads: list[DayHead] = []
    for day in ctx.dates:
        used = {item.lane for item, _s, _e in per_day[day]}
        shown = [lane for lane in lanes if lane.always or lane.key in used]
        if not shown:
            shown = [Lane("none", "Nothing planned")]
        start_col = len(columns) + 2
        for lane in shown:
            columns.append(Column(len(columns), day, lane))
        day_heads.append(DayHead(day, start_col, len(shown)))

    by_day_lane = {(c.day, c.lane.key): c for c in columns}
    placed: list[Placed] = []
    for day in ctx.dates:
        day_cols = [c for c in columns if c.day == day]
        for item, start, end in per_day[day]:
            row = max(0, (_minutes(start) - first_minutes) // STEP_MINUTES)
            end_minutes = _end_minutes(start, end)
            end_row = min(rows_total, -(-(end_minutes - first_minutes) // STEP_MINUTES))
            if end_row <= row:
                continue
            if item.lane == ALL_LANES:
                col, span = day_cols[0].index + 2, len(day_cols)
                lane_label = ""
            else:
                column = by_day_lane.get((day, item.lane))
                if column is None:
                    continue
                col, span = column.index + 2, 1
                lane_label = column.lane.label
            placed.append(
                Placed(
                    item,
                    col,
                    span,
                    row + 1,
                    end_row - row,
                    f"{start:%H:%M}",
                    f"{end:%H:%M}" if end_minutes < 24 * 60 else "24:00",
                    lane_label,
                )
            )
    ticks = []
    for index in range(0, rows_total, 3):  # a label every 15 minutes
        minutes = first_minutes + index * STEP_MINUTES
        end = min(minutes + 60, 24 * 60 - 5)
        ticks.append(
            Tick(
                index + 1,
                f"{minutes // 60:02d}:{minutes % 60:02d}",
                minutes % 60 == 0,
                f"{end // 60:02d}:{end % 60:02d}",
            )
        )
    return CalGrid(first, rows_total, columns, day_heads, placed, ticks, list(ctx.notes))
