"""The calendar's event endpoints: ``calendar/event-move/`` moves an event through
``save_team_event``, and the Add events screen's proposed items and probe marks."""

from __future__ import annotations

from django.http import Http404

from core.archive import TournamentArchived
from core.calendar.moves import move_event
from core.concurrency import check_token
from core.roles import Cap
from core.team_events import plan as event_plan
from core.team_events.models import TeamEvent
from core.team_events.overlaps import summarise
from core.team_events.service import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    can_edit_event,
    editable_leagues,
    event_league_ids,
    unschedulable_leagues,
)
from core.views.calendar_api import (
    _Api,
    _BadRequest,
    _confirm,
    _json,
    _refuse,
)


class CalendarEventMoveView(_Api):
    """Move one event, keeping its length (anyone who may edit it, C-CAL-1)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        raw = str(body.get("event", ""))
        event = (
            self.tournament.team_events.filter(pk=int(raw))
            .prefetch_related("leagues", "teams__league", "staff_referees", "staff_users", "fields")
            .first()
            if raw.isdigit()
            else None
        )
        if event is None:
            raise Http404
        mine = editable_leagues(self.staff, self.tournament)
        if not can_edit_event(self.staff, event, editable=mine):
            return _json({"error": "You may not change this calendar item."}, 403)
        check_token(event, body.get("token"))
        starts_at = self.local_time(body.get("start"))
        confirm = _confirm(body)
        foreign = unschedulable_leagues(
            self.staff, self.tournament, event_league_ids(event), editable=mine
        )
        if foreign and not confirm["leagues"]:
            names = ", ".join(lg.abbrev for lg in foreign)
            return _json(
                {
                    "needs_confirm": True,
                    "strong": False,
                    "leagues": True,
                    "warnings": [
                        f"This calendar item touches {names}, whose schedule you may not edit. "
                        "Change it anyway?"
                    ],
                },
                409,
            )
        try:
            move_event(self.tournament, event, starts_at=starts_at, confirm=confirm["overlaps"])
        except TournamentArchived as exc:
            from core.mixins import archived_response

            return archived_response(request, exc.tournament)
        except TeamEventNeedsConfirmation as exc:
            return _json(
                {
                    "needs_confirm": True,
                    "strong": False,
                    "overlaps": True,
                    "leagues": confirm["leagues"],
                    "warnings": summarise(exc.warnings),
                },
                409,
            )
        except TeamEventError as exc:
            return _refuse(exc.errors)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        return _json({"ok": True, "message": f"Moved {event.name}."})


class _PlanBase(_Api):
    required_caps = Cap.SCHEDULE_EDIT
    allow_when_archived = True  # it only computes; saving the events refuses an archived event

    def read(self):
        body = self.body()
        try:
            params = event_plan.parse(self.tournament, body)
        except event_plan.PlanError as exc:
            raise _BadRequest(str(exc)) from exc
        return body, params


class EventPlanView(_PlanBase):
    """Add events: the proposed items of the form's "When" choice, with their warnings (POST)."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        _, params = self.read()
        try:
            items = event_plan.place(self.tournament, params)
        except event_plan.PlanError as exc:
            raise _BadRequest(str(exc)) from exc
        scope = event_plan.form_scope(params, self.tournament)
        rows = event_plan.marks(self.tournament, items, scope) if items else []
        teams = (
            [
                {"id": t.pk, "name": t.name, "league": t.league.abbrev}
                for t in event_plan.scope_teams(self.tournament, params)
            ]
            if params.mode == "per_team"
            else []
        )
        return _json(
            {
                "items": event_plan.as_json(self.tournament, items, rows),
                "teams": teams,
                "skipped": len(params.skip),
            }
        )


class EventProbeMarksView(_PlanBase):
    """Add events: red and amber marks and reasons for items the user moved or resized (POST)."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        body, params = self.read()
        try:
            items = event_plan.items_from_json(self.tournament, body.get("items") or [])
        except event_plan.PlanError as exc:
            raise _BadRequest(str(exc)) from exc
        scope = event_plan.form_scope(params, self.tournament)
        rows = (
            event_plan.marks(self.tournament, items, scope, exclude_pk=params.exclude_event)
            if items
            else []
        )
        return _json({"items": event_plan.as_json(self.tournament, items, rows)})
