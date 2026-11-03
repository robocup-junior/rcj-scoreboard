"""Event blocks as export items (#411)."""

from __future__ import annotations

import datetime as dt
import zoneinfo

from core.ical.export import ExportItem, ExportRequest
from core.models import EventBlock


def team_visible(block: EventBlock) -> bool:
    """May a team's feed show this block? Lunch and blocked periods always (they explain the
    gaps in a team's day); info blocks only when they are public (decision, 2026-10-29).
    Soft blocks are a planning aid and stay out."""
    if block.kind in (EventBlock.Kind.LUNCH, EventBlock.Kind.BLOCKED):
        return True
    return block.kind == EventBlock.Kind.INFO and block.public


def export_items(request: ExportRequest) -> list[ExportItem]:
    """Event and league feeds list every block of the event (a staff view of the venue). A team
    feed lists the lunch and blocked periods that apply to its league, since they explain the
    gaps in its day (``team_visible``); the referee feed lists none."""
    if request.scope not in ("event", "league", "team"):
        return []
    tz = zoneinfo.ZoneInfo(request.tournament.timezone)
    blocks = EventBlock.objects.filter(tournament=request.tournament).select_related("league")
    if request.scope == "league":
        blocks = [b for b in blocks if b.league_id in (None, request.leagues[0].pk)]
    elif request.scope == "team":
        league_id = request.team.league_id if request.team else None
        blocks = [b for b in blocks if team_visible(b) and b.league_id in (None, league_id)]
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
