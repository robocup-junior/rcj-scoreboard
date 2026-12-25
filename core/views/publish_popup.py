"""The publish pop-up's facts: what Publish would tell people, and what starts too soon for the
batching window. The pop-up itself is ``calendar_app.js`` (``wirePublish``)."""

from __future__ import annotations

import zoneinfo

from django.utils import timezone

from core.calendar.api_replies import json_reply
from core.publish import notice as publish_notice
from core.publish import state as publish_state
from core.publish.selection import parse_items, publishable, unpublished
from core.roles import Cap
from core.team_events.notify import affected_recipients
from core.team_events.writes import change_lines, location_warning
from core.views.calendar_api import _Api


def _match_change(match, tz) -> str:
    """ "was moved to Sat 14:20", "is new", "changed: table, referees"."""
    if not match.is_published:
        return "is new"
    changes = match.unpublished_changes
    if changes == ["start time"] and match.scheduled_start:
        return f"was moved to {match.scheduled_start.astimezone(tz):%a %H:%M %Z}"
    return "changed: " + ", ".join(changes)


class CalendarPublishPreviewView(_Api):
    """``GET ?items=match:1,event:2`` -> the list the pop-up shows: one row per match or event
    that Publish would change, with ``urgent`` set when it starts within the short-notice warning
    time. A match row's ``public`` is its matchup as the public will see it once published
    ("Winner QF1 vs Opponent to be decided" when it hides its placeholders). An event row has
    ``kind: "event"``, its name as ``code``, and ``no_location``: the warning when it holds no
    location (it is published anyway)."""

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        matches, events = publishable(
            self.staff, self.tournament, *parse_items(request.GET.get("items", "").split(","))
        )
        events = unpublished(events)
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        limit = self.tournament.schedule_template.short_notice_minutes
        now = timezone.now()

        def when(start) -> dict:
            minutes = int((start - now).total_seconds() // 60) if start else None
            return {
                "start": start.astimezone(tz).strftime("%a %H:%M %Z") if start else "",
                "minutes": minutes,
                "urgent": minutes is not None and 0 <= minutes <= limit,
            }

        items = [
            {
                "id": m.pk,
                "code": m.short_code,
                "public": f"{m.public_home_label} vs {m.public_away_label}",
                "what": _match_change(m, tz),
                **when(m.scheduled_start),
                "table": m.field_id,
                "changed": m.is_published,
            }
            for m in sorted(
                matches,
                key=lambda m: (m.scheduled_start is None, m.scheduled_start or now, m.pk),
            )
            if not m.is_published
            or m.publish_state == publish_state.CHANGED
            or m.published_snapshot is None
        ]
        for event in events:
            changed = event.publish_state == publish_state.CHANGED
            items.append(
                {
                    "id": event.pk,
                    "kind": "event",
                    "code": event.name,
                    "what": "changed: " + ", ".join(change_lines(event, tz) or ["details"])
                    if changed
                    else "is new",
                    **when(event.starts_at),
                    "table": None,
                    "changed": changed,
                    "no_location": location_warning(event),
                }
            )
        return json_reply(
            {
                "ok": True,
                "items": items,
                # Whom publishing the events tells (``None``: notifications are off, or no event).
                "notify": affected_recipients(self.tournament, events) if events else None,
                "warning_minutes": limit,
                "notices": list(publish_notice.NOTICES),
            }
        )
