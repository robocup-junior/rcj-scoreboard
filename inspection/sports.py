"""How a sport plugs into inspection: its occasions (matches, runs) and defaults.

The ``inspection`` app never imports a sport. Each sport registers one ``OccasionKind``
(``inspection.occasions``) in its ``AppConfig.ready()``; the rules, pages and models ask
``hooks_for(sport)``. A sport key is the ``League.league_type`` value ("soccer", "rescue").
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING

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


# What a league of a sport starts with when its first inspection point is added: robots per
# team and what a missing inspection means.
SPORT_DEFAULTS: dict[str, tuple[int, str]] = {"soccer": (2, "block"), "rescue": (1, "warn")}


def defaults_for(sport: str) -> tuple[int, str]:
    """``(robots_per_team, on_missing)`` a new league of ``sport`` starts with."""
    return SPORT_DEFAULTS.get(sport, (2, "block"))


def extra_tabs(sport: str) -> tuple[ExtraTab, ...]:
    """The hub tabs the sport adds (``OccasionKind.extra_tabs``, none by default)."""
    hooks = hooks_for(sport)
    return hooks.extra_tabs if hooks is not None else ()


def extra_tab_views() -> dict[str, str]:
    """``{view name: sport}`` of every registered sport's extra tabs."""
    return {tab.view_name: sport for sport in _REGISTRY for tab in extra_tabs(sport)}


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
