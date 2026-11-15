"""How a sport plugs into inspection: its occasions (matches, runs) and defaults.

The ``inspection`` app never imports a sport. Each sport registers one ``OccasionKind``
(``inspection.occasions``) in its ``AppConfig.ready()``; the rules, pages and models ask
``hooks_for(sport)``. A sport key is the ``League.league_type`` value ("soccer", "rescue").
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from inspection.models import Robot
    from inspection.occasions import OccasionKind


@dataclass(frozen=True)
class Occasion:
    """A moment a robot must be inspected before: one match or run of a team."""

    key: str  # "match:12": stored on ``Inspection.occasion``
    label: str  # "match 14 at 10:30"
    starts_at: datetime.datetime | None


@dataclass(frozen=True)
class ExtraTab:
    """A tab of the inspection hub that a sport's own page provides (soccer: Modules)."""

    key: str
    label: str
    view_name: str  # namespaced, reversible from the tournament slug alone
    cap: str  # the ``core.roles.Cap`` value the caller needs to open it
    prefix: str  # view-name prefix of the tab's page and the pages that belong to it


class SportDefaults(NamedTuple):
    """What a league of a sport starts with when its first inspection point is added."""

    robots_per_team: int
    on_missing: str  # what a missing inspection means
    robots_fixed: bool = False  # the sport fields exactly this many robots: not a setting


SPORT_DEFAULTS: dict[str, SportDefaults] = {
    "soccer": SportDefaults(2, "block"),
    "rescue": SportDefaults(1, "warn", robots_fixed=True),
}


def defaults_for(sport: str) -> SportDefaults:
    """What a new league of ``sport`` starts with (soccer's for an unknown sport)."""
    return SPORT_DEFAULTS.get(sport, SPORT_DEFAULTS["soccer"])


def extra_tabs(sport: str) -> tuple[ExtraTab, ...]:
    """The hub tabs the sport adds (``OccasionKind.extra_tabs``, none by default)."""
    hooks = hooks_for(sport)
    return hooks.extra_tabs if hooks is not None else ()


def extra_tab_views() -> dict[str, str]:
    """``{view name: sport}`` of every registered sport's extra tabs."""
    return {tab.view_name: sport for sport in _REGISTRY for tab in extra_tabs(sport)}


def tab_prefixes(tab_key: str | None = None) -> tuple[str, ...]:
    """The view-name prefixes of the registered sports' extra tabs (those of ``tab_key`` only,
    when given): the tab's page and the pages that belong to it (edit, delete)."""
    return tuple(
        tab.prefix
        for sport in _REGISTRY
        for tab in extra_tabs(sport)
        if tab_key is None or tab.key == tab_key
    )


def view_prefixes(sport: str | None = None) -> tuple[str, ...]:
    """Every view-name prefix of the inspection pages a sport's own app provides: its tabs'
    and its other pages (``OccasionKind.view_prefixes``). All registered sports when ``sport`` is
    None."""
    out = []
    for key in _REGISTRY if sport is None else [sport]:
        hooks = hooks_for(key)
        if hooks is not None:
            out += [tab.prefix for tab in hooks.extra_tabs] + list(hooks.view_prefixes)
    return tuple(out)


def page_scripts(sport: str) -> tuple[str, ...]:
    """The static scripts the sport's robot panel needs (``OccasionKind.page_scripts``)."""
    hooks = hooks_for(sport)
    return hooks.page_scripts if hooks is not None else ()


def robot_extras(request, robot) -> str:
    """The sport's own panel for ``robot`` on the team page (``OccasionKind.robot_extras``);
    empty when the sport has none."""
    hooks = hooks_for(robot.team.league.league_type)
    return hooks.robot_extras(request, robot) if hooks is not None else ""


def can_scan(sport: str) -> bool:
    """Whether the sport reads module QR codes (``OccasionKind.has_scan``)."""
    hooks = hooks_for(sport)
    return hooks is not None and hooks.has_scan


def scan(sport: str, tournament, raw: str, staff) -> tuple[Robot | None, str]:
    """``(robot, "")`` for a module code of ``sport``, or ``(None, why not)``."""
    return hooks_for(sport).scan(tournament, raw, staff)


_REGISTRY: dict[str, OccasionKind] = {}


def register(sport: str, hooks: OccasionKind) -> None:
    _REGISTRY[sport] = hooks


def hooks_for(sport: str) -> OccasionKind | None:
    return _REGISTRY.get(sport)


def hooks_of_key(key: str) -> OccasionKind | None:
    """The registered sport whose occasion ``key`` is (``match:12`` is soccer's)."""
    return next((hooks for hooks in _REGISTRY.values() if hooks.pk(key) is not None), None)


def occasion_label(sport: str, key: str) -> str:
    hooks = hooks_for(sport)
    return hooks.occasion_label(key) if hooks is not None else ""


def occasion_error(robot, setup, key: str, *, correcting: bool = False) -> str | None:
    hooks = hooks_for(robot.team.league.league_type)
    if hooks is None:
        return "This sport has no inspection occasions."
    return hooks.occasion_error(robot, setup, key, correcting=correcting)


def occasion_starts(sport: str, keys) -> dict[str, datetime.datetime | None]:
    hooks = hooks_for(sport)
    return hooks.occasion_starts(keys) if hooks is not None else {}
