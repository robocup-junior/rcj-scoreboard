"""How a sport plugs into inspection: its occasions (matches, runs) and defaults.

The ``inspection`` app never imports a sport. Each sport registers one ``InspectionHooks`` in its
``AppConfig.ready()``; the rules, pages and models ask ``hooks_for(sport)``. A sport key is the
``League.league_type`` value ("soccer", "rescue").
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from inspection.models import Robot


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
# team and what a missing inspection means. Rescue is not a registered sport yet; this table
# is the one place both are named.
SPORT_DEFAULTS: dict[str, tuple[int, str]] = {"soccer": (2, "block"), "rescue": (1, "warn")}


def defaults_for(sport: str) -> tuple[int, str]:
    """``(robots_per_team, on_missing)`` a new league of ``sport`` starts with."""
    return SPORT_DEFAULTS.get(sport, (2, "block"))


def extra_tabs(sport: str) -> tuple[ExtraTab, ...]:
    """The hub tabs the sport adds (``InspectionHooks.extra_tabs``, none by default)."""
    hooks = hooks_for(sport)
    return tuple(getattr(hooks, "extra_tabs", ())) if hooks is not None else ()


def extra_tab_views() -> dict[str, str]:
    """``{view name: sport}`` of every registered sport's extra tabs."""
    return {tab.view_name: sport for sport in _REGISTRY for tab in extra_tabs(sport)}


def robot_extras(request, robot) -> str:
    """The sport's own panel for ``robot`` on the team page (``InspectionHooks.robot_extras``);
    empty when the sport has none."""
    hooks = hooks_for(robot.team.league.league_type)
    extras = getattr(hooks, "robot_extras", None)
    return extras(request, robot) if extras is not None else ""


def can_scan(sport: str) -> bool:
    """Whether the sport reads module QR codes (``InspectionHooks.scan``)."""
    return hasattr(hooks_for(sport), "scan")


def scan(sport: str, tournament, raw: str, staff) -> tuple[Robot | None, str]:
    """``(robot, "")`` for a module code of ``sport``, or ``(None, why not)``."""
    return hooks_for(sport).scan(tournament, raw, staff)


class InspectionHooks(Protocol):
    has_before_each: bool  # whether the sport has occasions at all
    names_single_robot: bool  # optional: with one robot per team messages say "the robot"
    occasion_noun: str  # what the sport calls an occasion in messages ("match", "run")
    extra_tabs: tuple[ExtraTab, ...]  # hub tabs the sport's own pages provide; () when none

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

    def before_each_warning(self, league) -> str | None:
        """What to tell the organizer who adds a "before each" point to ``league`` (how many of
        today's occasions it puts in front of the desk); None when there is nothing to say."""

    def surplus_robots_url(self, league) -> str | None:
        """Where robots above a league's lowered robots per team can be removed, if anywhere."""

    page_scripts: tuple[str, ...]  # optional: static scripts the sport's robot panel needs

    def robot_extras(self, request, robot) -> str:
        """Optional: HTML of the sport's own panel for ``robot`` on the team page (soccer: the
        modules attached to it). A sport without it shows none."""

    def scan(self, tournament, raw: str, staff) -> tuple[Robot | None, str]:
        """Optional: ``(robot, "")`` for a module code (scanned or typed), or ``(None, why not)``.
        A sport without it has no module QR search in the Inspections tab's filter bar."""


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
