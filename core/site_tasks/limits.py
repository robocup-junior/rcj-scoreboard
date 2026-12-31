"""On or off, and the number, of each site task: declared next to the check that uses it.

Each provider module declares its ``KINDS`` with :class:`SiteKind`, the names and defaults of
the shared contract for to-do settings (``core.ReminderRule``, category ``todo.<name>``, the row
without a tournament for the whole site). Until that shared code is on ``main`` the defaults
here are the values; :func:`rules` is the one place that reads them, so switching to the stored
site rows changes only this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from importlib import import_module


@dataclass(frozen=True)
class SiteKind:
    #: The step name: ``todo.<name>`` in ``core.ReminderRule.category``, at most 35 characters.
    name: str
    #: What it watches, as the settings card lists it.
    label: str
    #: ``{"limit": n}``: appears at this number (failures in a row, percent of free space).
    limit: int | None = None
    #: ``{"after_s": n}``: appears this many seconds after something happened.
    after_s: int | None = None
    lowest: int | None = None
    highest: int | None = None
    unit: str = ""


class SiteRules:
    """What the site's rules say for each kind: on or off, and its number."""

    def __init__(self, kinds: dict[str, SiteKind]):
        self.kinds = kinds

    def on(self, name: str) -> bool:
        return name in self.kinds

    def limit(self, name: str) -> int:
        return self.kinds[name].limit

    def after(self, name: str) -> timedelta:
        return timedelta(seconds=self.kinds[name].after_s)


def all_kinds() -> dict[str, SiteKind]:
    from core.site_tasks import PROVIDERS

    return {kind.name: kind for path in PROVIDERS for kind in import_module(path).KINDS}


def rules() -> SiteRules:
    """The site's rules for the site tasks (one query, once the stored rows exist)."""
    return SiteRules(all_kinds())
