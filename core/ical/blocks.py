"""Event blocks as export items (#411)."""

from __future__ import annotations

import datetime as dt
import zoneinfo

from core.ical.export import ExportItem, ExportRequest
from core.models import EventBlock


def export_items(request: ExportRequest) -> list[ExportItem]:
    """Event and league feeds list every block of the event (a staff view of the venue); the
    team and referee feeds are wider-shared and list none of them yet."""
    if request.scope not in ("event", "league"):
        return []
    tz = zoneinfo.ZoneInfo(request.tournament.timezone)
    blocks = EventBlock.objects.filter(tournament=request.tournament).select_related("league")
    if request.scope == "league":
        blocks = [b for b in blocks if b.league_id in (None, request.leagues[0].pk)]
    items = []
    for block in blocks:
        start = dt.datetime.combine(block.date, block.starts_at, tzinfo=tz)
        end = dt.datetime.combine(block.date, block.ends_at, tzinfo=tz)
        items.append(
            ExportItem(
                key=f"block-{block.pk}",
                summary=block.name,
                starts_at=start,
                ends_at=end,
                categories=(block.get_kind_display().split(" (")[0],),
            )
        )
    return items
