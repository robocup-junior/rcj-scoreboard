"""The Reminders step's panel (P-S13b'): one event category and one level at a time.

The panel is the calendar's Reminders panel (REM-B b) without a selection: the host picks the
category (Match first), then the level in the ``mode="where"`` tree (the tournament, a discipline,
a league or a team), edits the rows and saves that level on its own. The words of the effect are
the calendar panel's (``core.notifications.reminders_describe.describe_change``).

GET ``?category=match&level=l:teams:3`` returns the live line and the rows in effect; POST
``{category, level, verb, rows, preview?}`` previews or writes one level.
"""

from __future__ import annotations

import zoneinfo

from django.db import transaction

from core.archive import lock_tournament
from core.archive_views import archived_response
from core.calendar.api_replies import BadRequest, json_reply
from core.notifications import reminders
from core.notifications import reminders_describe as rd
from core.roles import Cap
from core.views.calendar_api import _Api


class SetupRemindersView(_Api):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def _read(self, category, value):
        try:
            level = rd.level_of_value(self.tournament, value)
            return level, rd.step_panel(self.tournament, level, category)
        except rd.PanelError as exc:
            raise BadRequest(str(exc)) from exc

    def get(self, request, *args, **kwargs):
        category = request.GET.get("category", "match")
        _level, panel = self._read(category, request.GET.get("level", "everyone"))
        return json_reply(panel)

    def post(self, request, *args, **kwargs):
        body = self.body()
        level, panel = self._read(body.get("category", "match"), body.get("level", "everyone"))
        sel = rd.category_sel(panel["category"])
        verb = body.get("verb", "replace")
        if verb not in rd.VERBS:
            raise BadRequest("Choose Replace, Add or Remove.")
        try:
            minutes = rd.parse_minutes(body.get("rows"))
            at = rd.parse_at(body.get("rows"), zoneinfo.ZoneInfo(self.tournament.timezone))
        except rd.PanelError as exc:
            raise BadRequest(str(exc)) from exc
        bullets = rd.describe_change(self.tournament, level, sel, verb, minutes, at)
        if body.get("preview"):
            return json_reply({"bullets": bullets, **panel})
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                # Saving a level also saves the suggested rest, so nothing stays "unsaved".
                reminders.seed(self.tournament)
                rd.apply(self.tournament, level, sel, verb, minutes, user=request.user, at=at)
        except rd.PanelError as exc:
            raise BadRequest(str(exc)) from exc
        after = rd.step_panel(self.tournament, level, panel["category"])
        return json_reply(
            {
                "ok": True,
                "message": f"Saved: {after['now']} for {after['line']}",
                "bullets": bullets,
                **after,
            }
        )
