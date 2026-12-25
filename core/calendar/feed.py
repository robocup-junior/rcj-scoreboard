"""Where the calendar's items come from: each sport gives its ``LeagueApp`` a ``calendar``
(``Provider``: soccer's matches, rescue's runs) and a ``mover`` (``Mover``).

``core.calendar.page`` builds the page from them and names no sport. ``items(ctx)`` is a list of
plain dicts the page's script reads (the keys: ``Provider``). Matches and runs go in the page's
``matches`` (one without a ``day`` waits in the tray, ``unplaced``); the calendar items
(``core.team_events.feed``) go in ``events``. ``people`` comes from ``ctx.people``: empty for a
caller who does not see the schedule.

Optional hooks give each league's grid (``league_grid``, one owner per league type) and the
stages a caller may shift (``stages``). A mover has the calendar writes (move, unplace, shift) of
a kind of placed item; the endpoints find and check the item, so a mover only says what a move
means for its sport and writes it.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Protocol

from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from django.urls import reverse

from core import league_apps
from core.calendar.api_replies import BadRequest
from core.calendar.entries import ScheduleEntry
from core.ids import parse_pk
from core.models import tournament_tz
from core.people import service as people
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

    @cached_property
    def tz(self) -> zoneinfo.ZoneInfo:
        return tournament_tz(self.tournament)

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
        """The item's people (``core.people.service.staffing``): nothing for a caller who does not see
        the schedule, so no name and no count of missing people reaches them."""
        return people.staffing(needs, assigned, self.role_marks) if self.people_ok else []

    def url(self, name: str, **kwargs) -> str:
        return reverse(name, kwargs={"slug": self.tournament.slug, **kwargs})


class Provider(Protocol):
    """A source of calendar items.

    ``items(ctx)``: plain dicts. Every item has ``id``, ``kind``, ``table`` (location id or
    ``None``), ``people``, ``edit`` and ``token``. A match or a run also has ``day`` (ISO date, or
    ``None`` while it waits in the tray), ``start`` (minutes after local midnight, ``None`` in the
    tray), ``dur`` (minutes), ``league``, ``stage``, ``code``,
    ``home``/``away``, ``homeTeam``/``awayTeam``, ``group``/``groupKey``, ``url``, ``version``,
    ``pending``, ``done``. A calendar item has ``segments`` (``[{"day", "start", "end"}]``),
    ``held`` and ``locations`` (location ids), ``scope``, ``drawnFor`` (the league ids whose
    calendar draws it, ``None`` for every league's) and the keys the item card reads.

    Optional hooks:

    - ``grid_league_types`` and ``grid(league, opens)``: the slot and grid anchors of the leagues
      of those types (``league_grid``). One provider per league type.
    - ``stages(ctx)``: ``[{"id", "name", "league"}]``, the stages whose matches the caller may
      shift together.
    - ``published(leagues, team)``: the matches or runs (``core.calendar.entries.ScheduleEntry``)
      teams and the public see, as published: of ``leagues``, or of ``team``. Cancelled ones and
      ones without a time are among them.
    - ``planned(team, public)``: rows of the team's schedule that are no match or run yet
      (``core.teams.schedule.TeamAppointment``).
    - ``seats(referee)``: the calendar feed items of the referee's own matches or runs
      (``core.ical.export.ExportItem``).
    """

    def items(self, ctx: FeedContext) -> list[dict]: ...


def providers() -> list[Provider]:
    """The sports' providers (the page lists matches before runs)."""
    return [app.calendar for app in league_apps.apps() if app.calendar is not None]


def from_hook(name: str, *args) -> list:
    """The rows every provider with the optional hook ``name`` answers (``Provider``)."""
    return [
        row
        for provider in providers()
        if hasattr(provider, name)
        for row in getattr(provider, name)(*args)
    ]


def published(*, leagues=None, team=None) -> list[ScheduleEntry]:
    """What teams and the public see of the matches and runs of ``leagues``, or of ``team``."""
    return from_hook("published", leagues, team)


@dataclass(frozen=True)
class Mover:
    """One kind of placed item (``noun``: ``"match"``, ``"run"``) and its calendar writes. The
    endpoints (``core.views.calendar_api``) pick one by ``kind``, find the item, check that the
    caller may move it and that it is current, and call the write, which answers a
    ``JsonResponse``. ``api`` is the endpoint's view and ``body`` its JSON.

    - ``rows(tournament)``: the items that can be named, with what the writes read;
    - ``name(row)``: how a sentence calls one ("SO-12");
    - ``movable(row)``: whether its schedule can change at all;
    - ``move(api, body, row)``, ``unplace(api, body, row)`` and ``shift(api, body, rows, minutes)``.

    Optional hooks (``None``: the kind does not offer it):

    - ``marks(api, row, days, minutes_from, minutes_to)``: the drag marks of one item;
    - ``swap(api, body)``: swap two items' slots;
    - ``move_column(api, body)``: move items to another location (a location is out);
    - ``publish_rows(staff, tournament, ids)``: the rows of ``ids`` the caller may publish,
      ``publish(tournament, rows, verb, actor)`` -> ``(changed, skipped, changed_ids)`` and
      ``placeholders(tournament, rows, hide, actor)`` -> number changed;
    - ``importance(api, body, row)`` and ``resolve(api, body, row)``: the match panel's
      Important value and Schedule automatically of one item; ``importance_choices`` are the
      ``(value, label)`` pairs of that Important pick list.
    """

    noun: str
    plural: str  # also the name of the list in a shift's body
    id_key: str  # the name of the item's id in the body of a write
    rows: Any
    name: Any
    movable: Any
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

    def row(self, tournament, raw):
        """The item of ``tournament`` with the posted id ``raw``."""
        pk = parse_pk(raw)
        if pk is None:
            raise BadRequest(f"Name a {self.noun}.")
        return get_object_or_404(self.rows(tournament), pk=pk)

    def may_move(self, staff, row) -> bool:
        return Cap.SCHEDULE_EDIT in staff.caps(row.stage.league) and self.movable(row)

    def count(self, number: int) -> str:
        """ "1 match", "2 matches"."""
        return f"{number} {self.noun if number == 1 else self.plural}"


def _movers() -> list[Mover]:
    return [app.mover for app in league_apps.apps() if app.mover is not None]


def mover(kind) -> Mover | None:
    """The writes of ``kind``, or ``None`` when no app moves that kind."""
    return next((found for found in _movers() if found.noun == kind), None)


def importance_choices() -> list:
    """The match panel's Important pick list, from the mover that sets Important (none: ``[]``)."""
    for found in _movers():
        if found.importance is not None:
            return list(found.importance_choices)
    return []


def league_grid(league, opens: dict[str, list[datetime.time]]) -> dict:
    """``{"slot": minutes, "anchors": {day: minutes}}`` of ``league``, from the provider that
    keeps its league type's grid; ``opens`` are the starts of its locations' hours per ISO day."""
    owners = [
        provider
        for provider in providers()
        if league.league_type in getattr(provider, "grid_league_types", ())
    ]
    if len(owners) != 1:
        raise ImproperlyConfigured(
            f"One calendar provider keeps the grid of {league.league_type} leagues, not {len(owners)}."
        )
    return owners[0].grid(league, opens)
