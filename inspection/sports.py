"""How a sport plugs into inspection: its occasions (matches, runs) and defaults.

The ``inspection`` app never imports a sport. Each sport registers one ``InspectionHooks`` in its
``AppConfig.ready()``; the rules, pages and models ask ``hooks_for(sport)``. A sport key is the
``League.league_type`` value ("soccer", "rescue").
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Occasion:
    """A moment a robot must be inspected before: one match or run of a team."""

    key: str  # "match:12": stored on ``Inspection.occasion``
    label: str  # "match 14 at 10:30"
    starts_at: datetime.datetime | None


# What a league of a sport starts with when its first inspection point is added: robots per
# team and what a missing inspection means. Rescue is not a registered sport yet; this table
# is the one place both are named.
SPORT_DEFAULTS: dict[str, tuple[int, str]] = {"soccer": (2, "block"), "rescue": (1, "warn")}


def defaults_for(sport: str) -> tuple[int, str]:
    """``(robots_per_team, on_missing)`` a new league of ``sport`` starts with."""
    return SPORT_DEFAULTS.get(sport, (2, "block"))


class InspectionHooks(Protocol):
    has_before_each: bool  # whether the sport has occasions at all

    def next_occasion(self, team, now: datetime.datetime) -> Occasion | None:
        """The team's soonest occasion still to come."""

    def occasions_today(self, team, day: datetime.date) -> list[Occasion]:
        """The team's occasions on the tournament-local ``day``, in time order."""

    def occasion_label(self, key: str) -> str:
        """The words for one occasion key ("match 14"); ``""`` when it is gone."""

    def occasion_error(self, robot, setup, key: str, *, correcting: bool = False) -> str | None:
        """Why an inspection cannot be recorded for the occasion ``key`` (None when it can)."""

    def occasion_starts(self, keys) -> dict[str, datetime.datetime | None]:
        """When each occasion ``keys`` starts (absent or None: unscheduled)."""


_REGISTRY: dict[str, InspectionHooks] = {}


def register(sport: str, hooks: InspectionHooks) -> None:
    _REGISTRY[sport] = hooks


def hooks_for(sport: str) -> InspectionHooks | None:
    return _REGISTRY.get(sport)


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
