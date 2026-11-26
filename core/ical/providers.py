"""The export providers (#411): who contributes entries to a feed.

Each provider is a dotted path to ``export_items(request) -> Iterable[ExportItem]``. Sports own
their rows (``soccer.calendar.ical``); ``core.ical.blocks`` owns the venue-level events (blocks, lunch, notes).

``core.ical.team_events`` adds the team events of a team's and a referee's feed: only events
visible to teams or public, not cancelled, with their place and nothing else of the event.
"""

from __future__ import annotations

from django.utils.module_loading import import_string

from core.ical.export import ExportItem, ExportRequest

PROVIDER_PATHS = (
    "core.ical.blocks.export_items",
    "core.ical.team.export_items",
    "core.ical.team_events.export_items",
    "soccer.calendar.ical.export_items",
)


def collect_items(request: ExportRequest, paths=PROVIDER_PATHS) -> list[ExportItem]:
    items: list[ExportItem] = []
    for path in paths:
        items.extend(import_string(path)(request))
    return items
