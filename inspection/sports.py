"""How a sport plugs into inspection: its occasions (matches, runs) and defaults.

The ``inspection`` app never imports a sport. Each sport gives its ``LeagueApp`` one
``OccasionKind`` (``inspection.occasions``); the rules, pages and models ask the kind
``hooks_for(sport)`` gives. A sport key is the ``League.league_type`` value ("soccer",
"rescue").
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, NamedTuple

from core import league_apps

if TYPE_CHECKING:
    from inspection.occasions import OccasionKind


@dataclass(frozen=True)
class Occasion:
    """A moment a robot must be inspected before: one match or run of a team."""

    key: str  # "match:12": stored on ``Inspection.occasion``
    starts_at: datetime.datetime | None
    label: str = ""  # "match 14 at 10:30"

    def dated(self, day, tz) -> Occasion:
        """This occasion with its day in the label ("match #20 at 09:00 on Tue 22 Dec") when it
        starts on another day than ``day`` in ``tz``: a label carries only a time."""
        if self.starts_at is None:
            return self
        local = self.starts_at.astimezone(tz)
        if local.date() == day:
            return self
        return replace(self, label=f"{self.label} on {local:%a} {local.day} {local:%b}")


class SportDefaults(NamedTuple):
    """What a league of a sport starts with when its first inspection point is added."""

    robots_per_team: int
    on_missing: str  # what a missing inspection means
    robots_fixed: bool = False  # the sport fields exactly this many robots: not a setting


def _kinds() -> list[OccasionKind]:
    return [app.occasions for app in league_apps.apps() if app.occasions is not None]


def hooks_for(sport: str) -> OccasionKind:
    """The kind of ``sport``; a plain ``OccasionKind``, which has no occasions, for a
    sport without inspection."""
    from inspection.occasions import OccasionKind

    return league_apps.sport_app(sport).occasions or OccasionKind()


def hooks_of_key(key: str) -> OccasionKind | None:
    """The kind whose occasion ``key`` is (``match:12`` is soccer's)."""
    return next((hooks for hooks in _kinds() if hooks.pk(key) is not None), None)


def occasion_starts(keys) -> dict[str, datetime.datetime | None]:
    """When each occasion in ``keys``, of any sport, starts (absent or None: unscheduled)."""
    out = {}
    for hooks in _kinds():
        out.update(hooks.occasion_starts(keys))
    return out


def view_prefixes() -> tuple[str, ...]:
    """Every view-name prefix of the inspection pages the sports' own apps provide."""
    return tuple(prefix for hooks in _kinds() for prefix in hooks.view_prefixes)
