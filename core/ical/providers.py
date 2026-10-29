"""The export providers (#411): who contributes entries to a feed.

Each provider is a dotted path to ``export_items(request) -> Iterable[ExportItem]``. Sports own
their rows (``soccer.ical``, ``rescue.ical``); ``core.ical.blocks`` owns event blocks.

HOOK for #435 (team events): add ``"core.team_events_ical.export_items"`` here once that model
exists. A team-event provider must return only events whose visibility is ``teams`` or
``public`` (never staff-only), with their place, and nothing else of the event.
"""

from __future__ import annotations

from django.utils.module_loading import import_string

from core.ical.export import ExportItem, ExportRequest

PROVIDER_PATHS = (
    "core.ical.blocks.export_items",
    "core.ical.team.export_items",
    "soccer.ical.export_items",
    "rescue.ical.export_items",
)


def collect_items(request: ExportRequest, paths=PROVIDER_PATHS) -> list[ExportItem]:
    items: list[ExportItem] = []
    for path in paths:
        items.extend(import_string(path)(request))
    return items
