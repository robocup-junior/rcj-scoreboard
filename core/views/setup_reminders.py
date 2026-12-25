"""The Reminders step's panel: one event category and one level at a time.

The panel is the calendar's Reminders panel without a selection: the host picks the
category (Match first), then the level in the ``mode="where"`` tree (the tournament, a discipline,
a league or a team), edits the rows and saves that level on its own. The words of the effect are
the calendar panel's (``core.notifications.reminders_describe.ReminderPanel.describe``).

GET ``?category=match&level=l:teams:3`` returns the live line, the rows in effect and the
``token`` of what it shows; POST ``{category, level, verb, rows, token, preview?}`` previews or
writes one level. A write whose token no longer matches is refused (409, ``stale``).
"""

from __future__ import annotations

from django.db import transaction

from core.archive import lock_tournament
from core.calendar.api_replies import BadRequest, json_reply
from core.concurrency import snapshot_token, token_matches
from core.models import tournament_tz
from core.notifications import reminders
from core.notifications.reminders_describe import VERBS, Level, ReminderPanel, Sel, parse_entries
from core.roles import Cap
from core.views.calendar_api import _Api

STALE = "These reminders changed since you opened them. Nothing was saved."


def _shown(tournament, level, category) -> dict:
    """The panel and the token of what it shows: the rows in effect at the level and where they
    come from (not the item count, which other pages change)."""
    panel = ReminderPanel(tournament).step(level, category)
    seen = {key: panel[key] for key in ("level", "category", "rows", "at", "now")}
    return {**panel, "token": snapshot_token(tournament, seen)}


class SetupRemindersView(_Api):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def _read(self, category, value):
        try:
            level = Level.from_tree(self.tournament, value)
            return level, _shown(self.tournament, level, category)
        except reminders.ReminderError as exc:
            raise BadRequest(str(exc)) from exc

    def get(self, request, *args, **kwargs):
        category = request.GET.get("category", "match")
        _level, panel = self._read(category, request.GET.get("level", "everyone"))
        return json_reply(panel)

    def post(self, request, *args, **kwargs):
        body = self.body()
        level, panel = self._read(body.get("category", "match"), body.get("level", "everyone"))
        sel = [Sel(category=panel["category"])]
        verb = body.get("verb", "replace")
        if verb not in VERBS:
            raise BadRequest("Choose Replace, Add or Remove.")
        try:
            entries = parse_entries(body.get("rows"), tournament_tz(self.tournament))
        except reminders.ReminderError as exc:
            raise BadRequest(str(exc)) from exc
        bullets = ReminderPanel(self.tournament).describe(level, sel, verb, entries)
        if body.get("preview"):
            return json_reply({"bullets": bullets, **panel})
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                current = _shown(self.tournament, level, panel["category"])
                if not token_matches(current["token"], body.get("token")):
                    return json_reply({"stale": True, "error": STALE, "errors": [STALE]}, 409)
                # Saving a level also saves the suggested rest, so nothing stays "unsaved".
                reminders.seed(self.tournament)
                ReminderPanel(self.tournament).apply(level, sel, verb, entries, request.user)
                after = _shown(self.tournament, level, panel["category"])
        except reminders.ReminderError as exc:
            raise BadRequest(str(exc)) from exc
        return json_reply(
            {
                "ok": True,
                "message": f"Saved: {after['now']} for {after['line']}",
                "bullets": bullets,
                **after,
            }
        )
