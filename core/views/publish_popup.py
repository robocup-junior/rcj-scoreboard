"""The publish pop-up's facts (MAIL-C a, P-P1): what Publish would tell people, and what starts
too soon for the batching window. The pop-up itself is ``calendar_app.js`` (``wirePublish``).

``items`` are matches today (``matches: [ids]``). The events part waits for P-C19: the same
answer then takes ``items: [{kind, id}]`` and ``core.publish_items`` supplies the event rows.
"""

from __future__ import annotations

import zoneinfo

from django.utils import timezone

from core import publish_bar
from core.roles import Cap
from core.views.calendar_api import _Api, _json
from soccer.models import Match
from soccer.published import CHANGED, FIELD_LABELS, changed_fields, snapshot_of


def _what(match, tz) -> str:
    """"was moved to Sat 14:20", "is new", "changed: table, referees"."""
    if not match.is_published:
        return "is new"
    keys = changed_fields(match.published_snapshot, snapshot_of(match))
    if keys == ["start"] and match.scheduled_start:
        return f"was moved to {match.scheduled_start.astimezone(tz):%a %H:%M}"
    return "changed: " + ", ".join(FIELD_LABELS[k] for k in keys)


class CalendarPublishPreviewView(_Api):
    """``POST {matches: [ids]}`` -> the list the pop-up shows: one row per match that Publish
    would change, with ``urgent`` set when it starts within the short-notice warning time."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        raw = body.get("matches")
        ids = [int(i) for i in raw if str(i).isdigit()] if isinstance(raw, list) else []
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        limit = publish_bar.short_notice_minutes(self.tournament)
        now = timezone.now()
        rows = (
            Match.objects.filter(pk__in=ids, stage__league__tournament=self.tournament)
            .select_related("stage__league", "field")
            .prefetch_related("match_referees")
            .order_by("scheduled_start", "pk")
        )
        items = []
        for m in rows:
            if Cap.SCHEDULE_EDIT not in self.staff.caps(m.stage.league):
                continue
            if m.is_published and m.publish_state != CHANGED and m.published_snapshot is not None:
                continue  # nothing to publish
            start = m.scheduled_start
            minutes = int((start - now).total_seconds() // 60) if start else None
            items.append(
                {
                    "id": m.pk,
                    "code": m.code.partition(":")[2] or m.code,
                    "what": _what(m, tz),
                    "start": start.astimezone(tz).strftime("%a %H:%M") if start else "",
                    "minutes": minutes,
                    "urgent": minutes is not None and 0 <= minutes <= limit,
                    "table": m.field_id,
                    "changed": m.is_published,
                }
            )
        return _json(
            {
                "ok": True,
                "items": items,
                "warning_minutes": limit,
                "notices": list(publishing_notices()),
            }
        )


def publishing_notices():
    from core import publish_notice

    return publish_notice.NOTICES

