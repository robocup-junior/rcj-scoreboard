"""The export providers (#411): who contributes entries to a feed.

Core owns the venue-level events (``core.ical.blocks``: blocks, lunch, notes), a team's schedule
(``core.ical.team``) and the calendar items of a team's and a referee's feed
(``core.ical.team_events``: only items visible to teams or public, not cancelled, with their
location and nothing else of the item). Matches, runs and whatever else a sport schedules come
from the calendar's providers (``core.calendar.feed``): each with an ``ical(request)`` hook adds
its rows, so this module names no sport.
"""

from __future__ import annotations

from django.utils.module_loading import import_string

from core.calendar import feed as calendar_feed
from core.ical.export import ExportItem, ExportRequest

PROVIDER_PATHS = (
    "core.ical.blocks.export_items",
    "core.ical.team.export_items",
    "core.ical.team_events.export_items",
)


def collect_items(request: ExportRequest, paths=PROVIDER_PATHS) -> list[ExportItem]:
    items: list[ExportItem] = []
    for path in paths:
        items.extend(import_string(path)(request))
    for provider in calendar_feed.providers():
        if hasattr(provider, "ical"):
            items.extend(provider.ical(request))
    return items
