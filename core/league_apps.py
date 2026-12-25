"""What each app adds to a tournament: one ``LeagueApp`` per app, registered in its
``AppConfig.ready()``. ``core`` and ``inspection`` ask the apps here, so they name none of them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


def _nothing(*args, **kwargs) -> tuple:
    return ()


@dataclass(frozen=True, kw_only=True)
class LeagueApp:
    """One app's hooks. An app leaves out what it does not add, and callers need not check."""

    #: The app's name. A sport's is the ``League.league_type`` of its leagues.
    key: str
    #: The app serves the leagues of every sport; otherwise it is a sport.
    every_sport: bool = False
    #: The calendar's matches or runs (``core.calendar.feed.Provider``) and their writes (``Mover``).
    calendar: Any = None
    mover: Any = None
    #: What a robot is inspected before (``inspection.occasions.OccasionKind``).
    occasions: Any = None
    #: ``load(ctx)`` reads the app's rows once per tournament, into ``ctx.data[key]``;
    #: ``items(league, ctx)`` are a league's to-dos (``core.setup.todo``).
    todo: Any = None
    #: The app's part of the tournament ZIP: ``FIELDS``, ``LEFT_OUT``, ``EXTRA_SCOPES`` (optional),
    #: ``csv_files(tournament, tz)`` and ``tables(league)`` (``core.setup.tournament_export``).
    export: Any = None
    #: ``notices(tournament)``: the ``core.notifications.items.Item`` rows people are told about.
    notices: Callable = _nothing
    #: ``standings_tables(league, stage, caps, overall=)``: the ``core.standings_pdf`` tables.
    standings_tables: Callable = _nothing
    #: ``provision(league, entry=, subleague=)``: what a new league starts with. ``entry`` is its
    #: ``CatalogLeague`` (``None``: not a standard league), ``subleague`` a Rescue league's.
    provision: Callable = _nothing


_apps: dict[str, LeagueApp] = {}


def register(app: LeagueApp) -> None:
    """Add ``app``; registering its key again replaces the earlier one."""
    _apps[app.key] = app


def apps() -> list[LeagueApp]:
    """The registered apps, in the order of ``INSTALLED_APPS``: soccer before rescue."""
    return list(_apps.values())


def sport_app(league_type: str) -> LeagueApp:
    """The app of a sport's leagues; one that adds nothing for a sport without an app (OnStage)."""
    return _apps.get(league_type) or LeagueApp(key=league_type)
