"""Where the calendar's items come from (#553): one provider per kind of item.

``core.calendar_page`` builds the page from whatever is registered here and knows no sport.
Each app registers its provider in ``AppConfig.ready()``: soccer's matches (``"match"``),
rescue's runs (``"run"``), the calendar items (``"event"``, ``core.team_events_feed``).

A provider has a ``key`` and ``items(ctx)``: a list of plain dicts the page's script reads. Every
item carries ``kind``, ``table`` (the id of the location it is on, or ``None``), ``people``
(``ctx.people``: empty for a caller who does not see the schedule), ``edit`` and ``token``,
besides the keys of its own sort. Matches and runs go in the page's ``matches`` (one without a
``day`` waits in the tray, ``unplaced``); calendar items go in ``events``.

The provider that keeps the schedule settings also answers ``grid(league, opens)``: the league's
slot and grid anchors (``league_grid``).
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Protocol

from django.urls import reverse

from core import people
from core.roles import Cap


def minutes(moment: datetime.datetime) -> int:
    """Minutes after midnight of a local time."""
    return moment.hour * 60 + moment.minute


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

    def people(self, needs, assigned) -> list[dict]:
        """The item's people (``core.people.staffing``): nothing for a caller who does not see
        the schedule, so no name and no count of missing people reaches them."""
        return people.staffing(needs, assigned) if self.people_ok else []

    def url(self, name: str, **kwargs) -> str:
        return reverse(name, kwargs={"slug": self.tournament.slug, **kwargs})


class Provider(Protocol):
    key: str

    def items(self, ctx: FeedContext) -> list[dict]: ...


_providers: dict[str, Provider] = {}


def register(provider: Provider) -> None:
    """Add ``provider``; registering its key again replaces the earlier one."""
    _providers[provider.key] = provider


def providers() -> list[Provider]:
    """The registered providers, by key (the page lists matches before runs)."""
    return [_providers[key] for key in sorted(_providers)]


def league_grid(league, opens: dict[str, list[datetime.time]]) -> dict:
    """``{"slot": minutes, "anchors": {day: minutes}}`` of ``league``, from the provider that
    keeps the schedule settings; ``opens`` are the starts of its locations' hours per ISO day."""
    for provider in providers():
        grid = getattr(provider, "grid", None)
        if grid is not None:
            return grid(league, opens)
    raise LookupError("No calendar provider keeps the leagues' grid.")
