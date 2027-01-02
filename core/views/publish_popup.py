"""The publish pop-up's facts (MAIL-C a, P-P1): what Publish would tell people, and what starts
too soon for the batching window. The pop-up itself is ``calendar_app.js`` (``wirePublish``).

Items are matches (``matches`` / ``match:<pk>``) and events (``event:<pk>``): ``?items=match:1,event:2``
(``?matches=1,2`` still works). An event row has ``kind: "event"`` and its name as ``code``, and
``no_location``: the warning when it holds no location (it is published anyway, PB-01).
"""

from __future__ import annotations

import zoneinfo

from django.utils import timezone
from django.utils.translation import gettext as _

from core.calendar.api_replies import json_reply
from core.calendar.hours import day_time
from core.publish import bar as publish_bar
from core.roles import Cap
from core.team_events.models import SEAT_ROWS
from core.views.calendar_api import _Api
from soccer.models import Match
from soccer.publish.snapshot import CHANGED, FIELD_LABELS, changed_fields, snapshot_of


def _what(match, tz) -> str:
    """ "was moved to Sat 14:20", "is new", "changed: table, referees"."""
    if not match.is_published:
        return _("is new")
    keys = changed_fields(match.published_snapshot, snapshot_of(match))
    if keys == ["start"] and match.scheduled_start:
        return _("was moved to %(when)s") % {"when": day_time(match.scheduled_start.astimezone(tz))}
    return _("changed: %(what)s") % {"what": ", ".join(str(FIELD_LABELS[k]) for k in keys)}


class CalendarPublishPreviewView(_Api):
    """``GET ?items=match:1,event:2`` (or ``?matches=1,2,3``) -> the list the pop-up shows: one row
    per match or event that Publish would change, with ``urgent`` set when it starts within the
    short-notice warning time. A match row's ``public`` is its matchup as the public will see it
    once published ("Winner QF1 vs Opponent to be decided" when it hides its placeholders)."""

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        ids, event_ids = parse_items(request.GET.get("items", ""), request.GET.get("matches", ""))
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        limit = publish_bar.short_notice_minutes(self.tournament)
        now = timezone.now()
        rows = (
            Match.objects.filter(pk__in=ids, stage__league__tournament=self.tournament)
            .select_related("stage__league", "field", "home_team", "away_team")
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
                    "public": _("%(home)s vs %(away)s")
                    % {"home": m.public_home_label, "away": m.public_away_label},
                    "what": _what(m, tz),
                    "start": day_time(start.astimezone(tz)) if start else "",
                    "minutes": minutes,
                    "urgent": minutes is not None and 0 <= minutes <= limit,
                    "table": m.field_id,
                    "changed": m.is_published,
                }
            )
        event_items = self.event_rows(event_ids, tz, limit, now)
        items += event_items
        return json_reply(
            {
                "ok": True,
                "items": items,
                "notify": self.notify(event_items),
                "warning_minutes": limit,
                "notices": list(publishing_notices()),
            }
        )

    def notify(self, event_items):
        """What publishing the events will tell people (addresses, teams, batching), or ``None``
        when notifications are off or no event is in the list."""
        from core.team_events.writes import publish_notice

        ids = [i["id"] for i in event_items]
        if not ids:
            return None
        events = list(self.tournament.team_events.filter(pk__in=ids))
        return publish_notice(self.tournament, events)

    def event_rows(self, event_ids, tz, limit, now) -> list[dict]:
        from core.publish import state as publish_state
        from core.team_events.service import can_edit_event, editable_leagues, event_league_ids
        from core.team_events.writes import change_lines, event_can_publish, location_warning

        if not event_ids:
            return []
        mine = editable_leagues(self.staff, self.tournament)
        events = self.tournament.team_events.filter(pk__in=event_ids).prefetch_related(
            "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
        )
        rows = []
        for e in events.order_by("starts_at", "pk"):
            state = publish_state.state(e)
            if not event_can_publish(e) or state == publish_state.PUBLISHED:
                continue  # nothing to publish
            if not can_edit_event(self.staff, e, editable=mine) or not (
                Cap.TOURNAMENT_SETTINGS in self.staff.caps()
                or event_league_ids(e) & {lg.pk for lg in mine}
            ):
                continue
            minutes = int((e.starts_at - now).total_seconds() // 60)
            rows.append(
                {
                    "id": e.pk,
                    "kind": "event",
                    "code": e.name,
                    "what": _("is new")
                    if state == publish_state.DRAFT
                    else _("changed: %(what)s")
                    % {"what": ", ".join(change_lines(e, tz) or [_("details")])},
                    "start": day_time(e.starts_at.astimezone(tz)),
                    "minutes": minutes,
                    "urgent": 0 <= minutes <= limit,
                    "table": None,
                    "changed": state == publish_state.CHANGED,
                    "no_location": location_warning(e),
                }
            )
        return rows


def parse_items(items: str, matches: str = "") -> tuple[list[int], list[int]]:
    """``(match ids, event ids)`` of ``match:1,event:2`` plus the older ``matches=1,2``."""
    match_ids = [int(i) for i in matches.split(",") if i.isdigit()]
    event_ids = []
    for key in items.split(","):
        kind, _, ident = key.strip().partition(":")
        if ident.isdigit() and kind == "match":
            match_ids.append(int(ident))
        elif ident.isdigit() and kind == "event":
            event_ids.append(int(ident))
    return list(dict.fromkeys(match_ids)), list(dict.fromkeys(event_ids))


def publishing_notices():
    from core.publish import notice as publish_notice

    return publish_notice.NOTICES
