"""Where the calendar's items come from (#553): one provider per kind of item.

``core.calendar.page`` builds the page from whatever is registered here and names no sport.
Each app registers its provider in ``AppConfig.ready()``: soccer's matches (``"match"``),
rescue's runs (``"run"``), the calendar items (``"event"``, ``core.team_events.feed``).

A provider has a ``key`` and ``items(ctx)``: a list of plain dicts the page's script reads (the
keys: ``Provider``). Matches and runs go in the page's ``matches`` (one without a ``day`` waits
in the tray, ``unplaced``); calendar items go in ``events``. ``people`` comes from
``ctx.people``: empty for a caller who does not see the schedule.

Optional hooks give each league's grid (``league_grid``, one owner per league type) and the
stages a caller may shift (``stages``). ``register_mover`` adds the calendar writes (move,
unplace, shift) of a kind of placed item.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Protocol

from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse

from core.people import seats as people
from core.people.role_shortfalls import RoleShortfalls
from core.roles import Cap


def minutes(moment: datetime.datetime) -> int:
    """Minutes after midnight of a local time."""
    return moment.hour * 60 + moment.minute


# Frozen with ``cached_property``: the cache writes ``__dict__`` directly, which a frozen
# dataclass allows; ``slots=True`` would remove ``__dict__`` and break it.
@dataclass(frozen=True)
class FeedContext:
    """One caller's view of one tournament, as every provider reads it."""

    tournament: Any
    staff: Any
    #: The leagues whose schedule the caller sees (``Cap.SCHEDULE_VIEW``).
    visible_leagues: list
    #: Every league of the tournament, in page order.
    all_leagues: tuple | list = ()
    #: Every location as ``{"id", "group", "leagues"}`` (league ids; empty: any league).
    locations: tuple | list = ()
    #: The tournament's days.
    days: tuple | list = ()
    #: The caller's ``RoleShortfalls``, when the page reads them for more than the feed.
    shortfalls: RoleShortfalls | None = None
    #: Pks of the calendar items a plan is about to replace: drafts are left out, published
    #: ones shown as cancelled.
    without: frozenset = frozenset()

    @cached_property
    def tz(self) -> zoneinfo.ZoneInfo:
        return zoneinfo.ZoneInfo(self.tournament.timezone)

    def local(self, moment: datetime.datetime) -> datetime.datetime:
        """``moment`` in the tournament's zone."""
        return moment.astimezone(self.tz)

    @cached_property
    def visible_ids(self) -> set[int]:
        return {league.pk for league in self.visible_leagues}

    @cached_property
    def people_ok(self) -> bool:
        """Who runs an item is staff information: names only for those who see the schedule."""
        return Cap.SCHEDULE_VIEW in self.staff.caps()

    @cached_property
    def role_marks(self) -> dict[str, str]:
        """``{SeatPerson.key: text}`` of the "!" after a name (``core.people.role_shortfalls``)."""
        return (self.shortfalls or RoleShortfalls(self.tournament, self.staff)).by_seat

    def people(self, needs, assigned) -> list[dict]:
        """The item's people (``core.people.seats.staffing``): nothing for a caller who does not see
        the schedule, so no name and no count of missing people reaches them."""
        return people.staffing(needs, assigned, self.role_marks) if self.people_ok else []

    def url(self, name: str, **kwargs) -> str:
        return reverse(name, kwargs={"slug": self.tournament.slug, **kwargs})


class Provider(Protocol):
    """A source of calendar items.

    ``items(ctx)``: plain dicts. Every item has ``id``, ``kind``, ``table`` (location id or
    ``None``), ``people``, ``edit`` and ``token``. A match or a run (any key but ``"event"``) also
    has ``day`` (ISO date, or ``None`` while it waits in the tray), ``start`` (minutes after local
    midnight, ``None`` in the tray), ``dur`` (minutes), ``league``, ``stage``, ``code``,
    ``home``/``away``, ``homeTeam``/``awayTeam``, ``group``/``groupKey``, ``url``, ``version``,
    ``pending``, ``done``. A calendar item has ``segments`` (``[{"day", "start", "end"}]``),
    ``held`` and ``locations`` (location ids), ``scope``, ``drawnFor`` (the league ids whose
    calendar draws it, ``None`` for every league's) and the keys the item card reads.

    Optional hooks:

    - ``grid_league_types`` and ``grid(league, opens)``: the slot and grid anchors of the leagues
      of those types (``league_grid``). One provider per league type; ``register`` refuses a
      second.
    - ``stages(ctx)``: ``[{"id", "name", "league"}]``, the stages whose matches the caller may
      shift together.
    """

    key: str

    def items(self, ctx: FeedContext) -> list[dict]: ...


_providers: dict[str, Provider] = {}
#: League type -> the provider that keeps that league type's grid.
_grids: dict[str, Provider] = {}


def register(provider: Provider) -> None:
    """Add ``provider``; registering its key again replaces the earlier one. Raises
    ``ImproperlyConfigured`` when another provider keeps the grid of one of its league types."""
    owned = tuple(getattr(provider, "grid_league_types", ()))
    for league_type in owned:
        owner = _grids.get(league_type)
        if owner is not None and owner.key != provider.key:
            raise ImproperlyConfigured(
                f"The {owner.key!r} calendar provider keeps the grid of {league_type} leagues; "
                f"{provider.key!r} cannot keep it too."  # not translated
            )
    for league_type in [t for t, p in _grids.items() if p.key == provider.key]:
        del _grids[league_type]
    _providers[provider.key] = provider
    for league_type in owned:
        _grids[league_type] = provider


def providers() -> list[Provider]:
    """The registered providers, by key (the page lists matches before runs)."""
    return [_providers[key] for key in sorted(_providers)]


@dataclass(frozen=True)
class Mover:
    """The calendar writes of one kind of placed item (``"match"``, ``"run"``): each takes the
    ``core.views.calendar_api`` view, the request and the JSON body (``shift`` also the minutes)
    and answers its ``JsonResponse``. The move, unplace and shift endpoints pick one by ``kind``.

    Optional hooks (``None``: the kind does not offer it):

    - ``marks(api, request, days, minutes_from, minutes_to)``: the drag marks of one item;
    - ``swap(api, request, body)``: swap two items' slots;
    - ``move_column(api, request, body)``: move items to another location (a location is out);
    - ``publish_rows(api, ids)``: the rows of ``ids`` the caller may publish (their tokens are
      checked), ``publish(api, rows, verb, actor)`` -> ``(changed, skipped, changed_ids)`` and
      ``placeholders(api, rows, hide, actor)`` -> number changed;
    - ``importance(api, request, body)`` and ``resolve(api, request, body)``: the match panel's
      Important value and Schedule automatically of one item; ``importance_choices`` are the
      ``(value, label)`` pairs of that Important pick list.
    """

    move: Any
    unplace: Any
    shift: Any
    marks: Any = None
    swap: Any = None
    move_column: Any = None
    publish_rows: Any = None
    publish: Any = None
    placeholders: Any = None
    importance: Any = None
    importance_choices: tuple = ()
    resolve: Any = None


_movers: dict[str, Mover] = {}


def register_mover(kind: str, mover: Mover) -> None:
    """Add the writes of ``kind``; registering it again replaces the earlier one."""
    _movers[kind] = mover


def mover(kind) -> Mover | None:
    """The writes of ``kind``, or ``None`` when no app moves that kind."""
    return _movers.get(kind) if isinstance(kind, str) else None


def importance_choices() -> list:
    """The match panel's Important pick list, from the mover that sets Important (none: ``[]``)."""
    for found in _movers.values():
        if found.importance is not None:
            return list(found.importance_choices)
    return []


def league_grid(league, opens: dict[str, list[datetime.time]]) -> dict:
    """``{"slot": minutes, "anchors": {day: minutes}}`` of ``league``, from the provider that
    keeps its league type's grid; ``opens`` are the starts of its locations' hours per ISO day."""
    owner = _grids.get(league.league_type)
    if owner is None:
        raise LookupError(
            f"No calendar provider keeps the grid of {league.league_type} leagues."  # not translated
        )
    return owner.grid(league, opens)


def stages(ctx: FeedContext) -> list[dict]:
    """The stages every provider with a ``stages`` hook offers (``Provider``)."""
    return [
        stage
        for provider in providers()
        if hasattr(provider, "stages")
        for stage in provider.stages(ctx)
    ]
