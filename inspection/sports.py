"""How a sport plugs into inspection: its occasions (matches, runs) and defaults.

The ``inspection`` app never imports a sport. Each sport registers one ``OccasionKind``
(``inspection.occasions``) in its ``AppConfig.ready()``; the rules, pages and models ask
``hooks_for(sport)``. A sport key is the ``League.league_type`` value ("soccer", "rescue").
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, NamedTuple

from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

if TYPE_CHECKING:
    from inspection.models import Robot
    from inspection.occasions import OccasionKind


@dataclass(frozen=True)
class Occasion:
    """A moment a robot must be inspected before: one match or run of a team."""

    key: str  # "match:12": stored on ``Inspection.occasion``
    label: str  # "match 14 at 10:30"
    starts_at: datetime.datetime | None

    def dated(self, day, tz) -> Occasion:
        """This occasion with its day in the label ("match #20 at 09:00 on Tue 22 Dec") when it
        starts on another day than ``day`` in ``tz``: a label carries only a time."""
        if self.starts_at is None:
            return self
        local = self.starts_at.astimezone(tz)
        if local.date() == day:
            return self
        date = date_format(local, pgettext("date format", "D j M"))
        return replace(
            self, label=_("%(occasion)s on %(date)s") % {"occasion": self.label, "date": date}
        )


class SportDefaults(NamedTuple):
    """What a league of a sport starts with when its first inspection point is added."""

    robots_per_team: int
    on_missing: str  # what a missing inspection means
    robots_fixed: bool = False  # the sport fields exactly this many robots: not a setting


#: What a sport without hooks starts with; a sport sets its own as ``OccasionKind.defaults``.
DEFAULTS = SportDefaults(2, "block")

#: What the rules call an occasion of a sport without hooks (a sport's is ``OccasionKind.noun``).
NEUTRAL_NOUN = "occasion"


def defaults_for(sport: str) -> SportDefaults:
    """What a new league of ``sport`` starts with (``OccasionKind.defaults``)."""
    hooks = hooks_for(sport)
    return hooks.defaults if hooks is not None else DEFAULTS


def view_prefixes(sport: str | None = None) -> tuple[str, ...]:
    """Every view-name prefix of the inspection pages a sport's own app provides
    (``OccasionKind.view_prefixes``). All registered sports when ``sport`` is None."""
    out = []
    for key in _REGISTRY if sport is None else [sport]:
        hooks = hooks_for(key)
        if hooks is not None:
            out += list(hooks.view_prefixes)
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


def occasion_heading(sport: str, key: str, tournament) -> str:
    hooks = hooks_for(sport)
    return hooks.occasion_heading(key, tournament) if hooks is not None else ""


def occasion_error(robot, setup, key: str, *, correcting: bool = False) -> str | None:
    hooks = hooks_for(robot.team.league.league_type)
    if hooks is None:
        return _("This sport has no inspection occasions.")
    return hooks.occasion_error(robot, setup, key, correcting=correcting)


def occasion_starts(sport: str, keys) -> dict[str, datetime.datetime | None]:
    hooks = hooks_for(sport)
    return hooks.occasion_starts(keys) if hooks is not None else {}
