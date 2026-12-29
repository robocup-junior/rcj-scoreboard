"""The tournament calendar's JSON endpoints: the data, the drag marks and the writes.

Every write goes through the services the forms use, which take the tournament lock (an archived
tournament answers 423 from the dispatch check, and again from the locked row), with the audit
log and the per-kind confirmations:

* ``calendar/move/``, ``calendar/unplace/``, ``calendar/shift/``, ``calendar/swap/``,
  ``calendar/move-column/``, the match panel's ``calendar/importance/`` and
  ``calendar/schedule-automatically/``, and the matches of ``calendar/publish/`` go to the mover
  the item's app registered with ``core.calendar.feed`` (body ``kind``, default ``"match"``:
  ``soccer.calendar.mover``, ``rescue.calendar_moves``); this module names no sport;
* ``calendar/event-move/`` moves an event through ``save_team_event``.

Nothing is refused for a soft or hard clash (amber / red): the answer is ``409`` with
``needs_confirm`` and the lines to show; the client asks again with the confirmation. What is
refused (``400``) is what no host could mean, e.g. a table that does not take the league.
"""

from __future__ import annotations

import datetime
import json
import zoneinfo

from django.db import transaction
from django.http import Http404
from django.views import View

from core.archive import TournamentArchived, lock_tournament
from core.calendar import feed as calendar_feed
from core.calendar.api_replies import (
    BadRequest,
    StaleRefusal,
    json_reply,
    read_confirm,
    refuse,
)
from core.calendar.moves import event_marks, move_event
from core.calendar.page import build_calendar_data, event_days
from core.concurrency import FORM_STALE, Stale, check_token, check_tokens, token_matches
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import Team
from core.notifications import reminders, reminders_describe
from core.publish import notice as publish_notice
from core.roles import Cap
from core.team_events import plan as event_plan
from core.team_events.models import SEAT_ROWS, TeamEvent
from core.team_events.overlaps import summarise
from core.team_events.service import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    can_edit_event,
    editable_leagues,
    event_league_ids,
    unschedulable_leagues,
)
from core.team_events.writes import event_can_publish, publish_events

MAX_SHIFT_MINUTES = 14 * 1440  # a shift beyond two weeks is a typo, not a schedule change

#: The publish verbs (the match mover's ``publish``), each with its toast word.
PUBLISH_LABELS = {
    "publish": "Published",
    "unpublish": "Unpublished",
    "republish": "Republished",
}
PUBLISH, REPUBLISH = "publish", "republish"


class _Api(CapabilityRequiredMixin, View):
    http_method_names = ["get", "post", "options"]

    def body(self) -> dict:
        try:
            data = json.loads(self.request.body or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise BadRequest("Send a JSON object.")
        return data

    def local_time(self, raw) -> datetime.datetime:
        try:
            moment = datetime.datetime.fromisoformat(str(raw))
        except ValueError as exc:
            raise BadRequest("Send the time as a local ISO time, e.g. 2027-04-09T09:00.") from exc
        return moment.replace(tzinfo=zoneinfo.ZoneInfo(self.tournament.timezone))

    def mover(self, body, hook="move") -> calendar_feed.Mover:
        """The writes of the item kind the body names (``kind``, default ``"match"``), which
        must offer ``hook``."""
        found = calendar_feed.mover(body.get("kind", "match"))
        if found is None or getattr(found, hook) is None:
            raise BadRequest("Name a kind of item that can be moved.")
        return found

    def check_items(self, body, matches=(), events=(), **kinds):
        """Every row's token against ``body["tokens"]`` (``"<kind>:<id>"``); ``kinds`` adds
        rows of other kinds, e.g. ``run=[...]``."""
        tokens = body.get("tokens") or {}
        if not isinstance(tokens, dict):
            raise BadRequest("Send each selected item's token.")
        check_tokens(
            (row, tokens.get(f"{kind}:{row.pk}"))
            for kind, rows in (("match", matches), ("event", events), *kinds.items())
            for row in rows
        )

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except (Stale, StaleRefusal) as exc:
            return json_reply(
                {
                    "stale": True,
                    "message": str(exc),
                    "state": build_calendar_data(self.tournament, self.staff),
                },
                409,
            )
        except BadRequest as exc:
            return json_reply({"error": str(exc), "errors": [str(exc)]}, 400)


class CalendarDataView(_Api):
    """The page's data again, for a refresh after a write or a change of Show by or the filters
    (``schedule.view``), with the page's query string: the same as the page opened with it, plus
    the list and the Show by bar as HTML. ``?venue=1`` is the Fields & rooms page's cut
    (``core.calendar.page.venue_only``); ``?league_page=<pk>`` a league page's
    (``core.calendar.page.league_only``); ``?window=<day>`` the small calendar's
    (``core.calendar.page.window_only``: the data only). ``?notices=1`` (the Calendar page, which
    shows them) adds the clash notices above it as HTML (``notices_html``)."""

    required_caps = Cap.SCHEDULE_VIEW

    def get(self, request, *args, **kwargs):
        from django.template.loader import render_to_string

        from core.calendar.component import app_page_context, list_html
        from core.views.calendar import clash_notices_html, show_by

        query = request.GET
        if query.get("window"):
            from core.calendar.page import build_calendar_data, window_only

            data = build_calendar_data(self.tournament, self.staff)
            return json_reply(window_only(data, query["window"]))
        league_page = query.get("league_page")
        if query.get("venue") or league_page:
            # The Fields & rooms page shows locations only, a league page by location: Show by
            # does not apply.
            query = query.copy()
            query.pop("by", None)
        data, list_data, extra = show_by(self.tournament, self.staff, query)
        if query.get("venue"):
            from core.calendar.page import venue_only

            data = list_data = venue_only(data)
        elif league_page:
            from core.calendar.page import league_only

            data = list_data = league_only(data, parse_pk(league_page))
        context = app_page_context(
            self.tournament,
            self.staff,
            request.GET,
            self.url("tournament:calendar"),
            data=data,
            list_data=list_data,
        )
        # No request: the context processors would load the whole page shell for each fragment.
        by_html = render_to_string(
            "calendar/_by_bar.html", {**context, **extra, "tournament": self.tournament}
        )
        day_html = render_to_string("calendar/_day_select.html", context)
        reply = {
            **data,
            "list_html": list_html(context, request),
            "by_html": by_html,
            "day_html": day_html,
        }
        if query.get("notices"):
            reply["notices_html"] = clash_notices_html(self.tournament, self.staff)
        return json_reply(reply)


class CalendarMarksView(_Api):
    """Amber, red and swap marks for the item being dragged (``schedule.edit``)."""

    required_caps = Cap.SCHEDULE_EDIT

    def days(self):
        known = {d.isoformat(): d for d in event_days(self.tournament)}
        raw = [d for d in self.request.GET.get("days", "").split(",") if d]
        chosen = [known[d] for d in raw if d in known]
        return chosen or list(known.values())

    def span(self):
        def number(name, default):
            raw = self.request.GET.get(name, "")
            return int(raw) if raw.isdigit() and int(raw) <= 1440 else default

        return number("from", 480), number("to", 1080)

    def get(self, request, *args, **kwargs):
        kind = request.GET.get("kind", "match")
        minutes_from, minutes_to = self.span()
        if kind == "event":
            event = self._event(request.GET.get("id", ""))
            if not can_edit_event(self.staff, event):
                return json_reply({"error": "You may not change this calendar item."}, 403)
            return json_reply(
                event_marks(event, self.days(), minutes_from=minutes_from, minutes_to=minutes_to)
            )
        mover = self.mover({"kind": kind}, "marks")
        return mover.marks(self, request, self.days(), minutes_from, minutes_to)

    def _event(self, raw):
        if not str(raw).isdigit():
            raise BadRequest("Name a calendar item.")
        event = (
            self.tournament.team_events.filter(pk=int(raw))
            .prefetch_related(
                "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
            )
            .first()
        )
        if event is None:
            raise Http404
        return event


class CalendarMoveView(_Api):
    """Move one placed item (``kind``, default ``"match"``) to a location and start
    (``schedule.edit`` in its league), through the kind's mover."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        return self.mover(body).move(self, request, body)


class CalendarSwapView(_Api):
    """Swap the slots of two matches in one audited operation. It always asks first."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        return self.mover(body, "swap").swap(self, request, body)


class CalendarUnplaceView(_Api):
    """Take one placed item (``kind``, default ``"match"``) off the calendar (``schedule.edit``):
    dropping it on the tray, or a match on the fixtures box."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        return self.mover(body).unplace(self, request, body)


class CalendarImportanceView(_Api):
    """The match panel: set one item's Important value (``schedule.edit`` in its league)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        return self.mover(body, "importance").importance(self, request, body)


class CalendarResolveView(_Api):
    """The match panel's Schedule automatically, for one item (``schedule.edit`` in its league;
    the kind's mover says what else it needs)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        return self.mover(body, "resolve").resolve(self, request, body)


class CalendarPublishView(_Api):
    """The publish split button on the calendar and the fixtures page: one verb for the
    selected matches and events (``items: [{kind, id}]``; ``matches: [ids]`` still works), those
    the caller may schedule (``schedule.edit``; an event: the one they may edit, C-CAL-1).
    Events are published through ``publish_events``, which keeps the first-publish welcome mail
    (queued once, whatever mix is published)."""

    required_caps = Cap.SCHEDULE_EDIT
    verbs = (*PUBLISH_LABELS, "hide_placeholders", "show_placeholders")

    def items(self, body) -> tuple[list[int], list[int]]:
        raw = body.get("matches")
        match_ids = [int(i) for i in raw if str(i).isdigit()] if isinstance(raw, list) else []
        event_ids = []
        for item in body.get("items") or []:
            if not isinstance(item, dict) or not str(item.get("id", "")).isdigit():
                continue
            if item.get("kind") == "match":
                match_ids.append(int(item["id"]))
            elif item.get("kind") == "event":
                event_ids.append(int(item["id"]))
        return list(dict.fromkeys(match_ids)), list(dict.fromkeys(event_ids))

    def post(self, request, *args, **kwargs):
        body = self.body()
        verb = body.get("verb")
        if verb not in self.verbs:
            raise BadRequest("Choose Publish, Unpublish or a placeholder setting.")
        ids, event_ids = self.items(body)
        matches = self.mover({"kind": "match"}, "publish")
        mine = matches.publish_rows(self, ids) if ids else []
        editable = editable_leagues(self.staff, self.tournament)
        host = Cap.TOURNAMENT_SETTINGS in self.staff.caps()
        events = [
            e
            for e in self.tournament.team_events.filter(pk__in=event_ids).prefetch_related(
                "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
            )
            if can_edit_event(self.staff, e, editable=editable)
            # In bulk, only the caller's own leagues (a host: any), as the old page did.
            and (host or event_league_ids(e) & {lg.pk for lg in editable})
        ]
        if verb in ("hide_placeholders", "show_placeholders"):
            events = []
        if not mine and not events:
            raise BadRequest("Select at least one item you may publish.")
        notice = body.get("notice", publish_notice.BATCH)
        if notice not in publish_notice.NOTICES:
            raise BadRequest("Choose Send now, Wait for batching or Don't notify.")
        self.check_items(body, mine, events)
        if verb in (PUBLISH, REPUBLISH) and any(not event_can_publish(event) for event in events):
            raise BadRequest("A cancelled draft cannot be published. Nothing was published.")
        changed = 0
        skipped = []
        done_events = []
        try:
            if verb in ("hide_placeholders", "show_placeholders"):
                changed = matches.placeholders(
                    self, mine, verb == "hide_placeholders", request.user
                )
                return json_reply(
                    {"ok": True, "message": f"Placeholder settings saved ({changed} changed)."}
                )
            with transaction.atomic():
                changed_ids = []
                if mine:
                    changed, skipped, changed_ids = matches.publish(self, mine, verb, request.user)
                if events:
                    try:
                        done_events = publish_events(self.tournament, events, verb)
                    except TeamEventError as exc:
                        raise BadRequest(" ".join(exc.errors)) from exc
            if verb in (PUBLISH, REPUBLISH) and (changed or done_events):
                publish_notice.apply(
                    self.tournament, notice, changed_ids, event_pks=[e.pk for e in done_events]
                )
        except TournamentArchived as exc:
            # Archived between the page load and the locked write: the same 423 as the other
            # calendar writes.
            from core.mixins import archived_response

            return archived_response(request, exc.tournament)
        text = f"{PUBLISH_LABELS[verb]} {changed} match(es)."
        if events:
            text = f"{PUBLISH_LABELS[verb]} {changed} match(es) and {len(done_events)} calendar item(s)."
        if skipped:
            text += " Skipped: " + "; ".join(skipped[:6]) + "."
        return json_reply({"ok": True, "message": text})


class CalendarEventMoveView(_Api):
    """Move one event, keeping its length (anyone who may edit it, C-CAL-1)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        raw = str(body.get("event", ""))
        event = (
            self.tournament.team_events.filter(pk=int(raw))
            .prefetch_related(
                "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
            )
            .first()
            if raw.isdigit()
            else None
        )
        if event is None:
            raise Http404
        mine = editable_leagues(self.staff, self.tournament)
        if not can_edit_event(self.staff, event, editable=mine):
            return json_reply({"error": "You may not change this calendar item."}, 403)
        check_token(event, body.get("token"))
        starts_at = self.local_time(body.get("start"))
        # ``from``/``table``: dropped from one of its locations onto another (any group).
        swap_field = None
        if body.get("table") is not None:
            source = next((f for f in event.fields.all() if f.pk == _int(body.get("from"))), None)
            target = self.tournament.fields.filter(pk=_int(body.get("table"))).first()
            if source is None or target is None:
                raise BadRequest(
                    "Choose one of the item's locations and the location to move it to."
                )
            if target.pk != source.pk:
                if any(f.pk == target.pk for f in event.fields.all()):
                    raise BadRequest(f"{event.name} already holds {target.name}.")
                swap_field = (source, target)
        confirm = read_confirm(body)
        foreign = unschedulable_leagues(
            self.staff, self.tournament, event_league_ids(event), editable=mine
        )
        if foreign and not confirm["leagues"]:
            names = ", ".join(lg.abbrev for lg in foreign)
            return json_reply(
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
            move_event(
                self.tournament,
                event,
                starts_at=starts_at,
                confirm=confirm["overlaps"],
                swap_field=swap_field,
            )
        except TournamentArchived as exc:
            from core.mixins import archived_response

            return archived_response(request, exc.tournament)
        except TeamEventNeedsConfirmation as exc:
            return json_reply(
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
            return refuse(exc.errors)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        return json_reply({"ok": True, "message": f"Moved {event.name}."})


class CalendarShiftView(_Api):
    """Move the selected items of one kind (``kind``, default ``"match"``) together by a delta:
    the drag of a selection (``schedule.edit``). The kind's mover says what the shift collides
    with: ``preview`` answers per item for the drag, the first real call asks, the confirmed one
    writes. A red level needs the stronger confirmation. Nothing is refused for a clash."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        minutes = body.get("minutes")
        if type(minutes) is not int or not minutes or minutes % 5:
            raise BadRequest("Shift by a number of minutes in steps of 5.")
        if abs(minutes) > MAX_SHIFT_MINUTES:
            raise BadRequest("Shift by at most 14 days at once.")
        return self.mover(body).shift(self, request, body, minutes)


class CalendarRemindersView(_Api):
    """The Reminders panel (P-C13, REM-B b). GET ``?items=match:1,event:2`` returns the levels the
    selection touches with what is in effect now; POST ``{items, level, verb, rows}`` writes the
    rules (``replace``, ``add`` or ``remove``) and ``{..., "preview": true}`` only describes the
    change. Items and leagues need ``schedule.edit`` for the leagues they belong to; the
    discipline and tournament levels are for hosts."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    def keys(self, raw) -> list[str]:
        if isinstance(raw, str):
            raw = raw.split(",")
        return [k for k in dict.fromkeys(str(x).strip() for x in raw or []) if k][:500]

    def get(self, request, *args, **kwargs):
        keys = self.keys(request.GET.get("items", ""))
        from core.team_events.service import can_see_drafts

        published_only = not can_see_drafts(
            self.staff, editable=editable_leagues(self.staff, self.tournament)
        )
        return json_reply(
            reminders_describe.panel(self.tournament, keys, published_only=published_only)
        )

    def level(self, raw) -> dict:
        raw = raw if isinstance(raw, dict) else {}
        kind = raw.get("type")
        if kind == "team":
            team = Team.objects.filter(
                pk=raw.get("team") if str(raw.get("team")).isdigit() else 0,
                league__tournament=self.tournament,
            ).first()
            if team is None:
                raise BadRequest("Choose a team of this tournament.")
            return {"type": "team", "team": team.pk}
        if kind == "league":
            league = self.tournament.leagues.filter(pk=raw.get("league")).first()
            if league is None:
                raise BadRequest("Choose a league of this tournament.")
            return {"type": "league", "league": league.pk}
        if kind == "discipline":
            if raw.get("discipline") not in TeamEvent.Discipline.values:
                raise BadRequest("Choose Soccer, Rescue or OnStage.")
            return {"type": "discipline", "discipline": raw["discipline"]}
        if kind in ("items", "tournament"):
            return {"type": kind}
        raise BadRequest("Choose which level to change.")

    def allowed(self, level, sel) -> str:
        """An empty string, or why the caller may not write there."""
        host = Cap.TOURNAMENT_SETTINGS in self.staff.caps()
        if host:
            return ""
        if level["type"] in ("discipline", "tournament"):
            return "Only organizers can set reminders for Soccer, Rescue or OnStage or the whole tournament."
        if level["type"] == "team":
            leagues = {Team.objects.get(pk=level["team"]).league_id}
        elif level["type"] == "items":
            leagues = {s.league_id for s in sel}
        else:
            leagues = {level["league"]}
        by_id = {lg.pk: lg for lg in self.tournament.leagues.all()}
        for league_id in leagues:
            if league_id is None or Cap.SCHEDULE_EDIT not in self.staff.caps(by_id[league_id]):
                return "You may not set reminders for items outside the leagues you schedule."
        return ""

    def post(self, request, *args, **kwargs):
        body = self.body()
        level = self.level(body.get("level"))
        sel = reminders_describe.selection(self.tournament, self.keys(body.get("items")))
        verb = body.get("verb", "replace")
        try:
            minutes = reminders_describe.parse_minutes(body.get("rows"))
            at = reminders_describe.parse_at(
                body.get("rows"), zoneinfo.ZoneInfo(self.tournament.timezone)
            )
        except reminders_describe.PanelError as exc:
            raise BadRequest(str(exc)) from exc
        if why := self.allowed(level, sel):
            return json_reply({"error": why, "errors": [why]}, 403)
        if body.get("preview"):
            if verb not in reminders_describe.VERBS:
                raise BadRequest("Choose Replace, Add or Remove.")
            return json_reply(
                {
                    "bullets": reminders_describe.describe_change(
                        self.tournament, level, sel, verb, minutes, at
                    )
                }
            )
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        bullets = reminders_describe.describe_change(self.tournament, level, sel, verb, minutes, at)
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                current = reminders.edit_token(
                    self.tournament, reminders.load_rules(self.tournament)
                )
                if not token_matches(current, body.get("reminder_token")):
                    return json_reply({"error": FORM_STALE, "stale": True}, 409)
                written = reminders_describe.apply(
                    self.tournament, level, sel, verb, minutes, user=request.user, at=at
                )
        except reminders_describe.PanelError as exc:
            raise BadRequest(str(exc)) from exc
        return json_reply({"ok": True, "written": written, "bullets": bullets})


class _PlanBase(_Api):
    required_caps = Cap.SCHEDULE_EDIT
    allow_when_archived = True  # it only computes; saving the events refuses an archived event

    def read(self):
        body = self.body()
        try:
            params = event_plan.parse(self.tournament, body)
        except event_plan.PlanError as exc:
            raise BadRequest(str(exc)) from exc
        return body, params


class EventPlanView(_PlanBase):
    """Add events: the proposed items of the form's "When" choice, with their warnings (POST)."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        _, params = self.read()
        try:
            items = event_plan.place(self.tournament, params)
        except event_plan.PlanError as exc:
            raise BadRequest(str(exc)) from exc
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
        return json_reply(
            {
                "items": event_plan.as_json(self.tournament, items, rows),
                "teams": teams,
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
            raise BadRequest(str(exc)) from exc
        scope = event_plan.form_scope(params, self.tournament)
        rows = (
            event_plan.marks(self.tournament, items, scope, exclude_pk=params.exclude_event)
            if items
            else []
        )
        return json_reply({"items": event_plan.as_json(self.tournament, items, rows)})


class CalendarMoveColumnView(_Api):
    """Move matches to another location, the regular gesture (P-C12; CAL-13 b, CAL-14 b, K-7),
    through the kind's mover (``kind``, default ``"match"``). The answer lists every item as
    moved, needs your confirmation or refused. ``schedule.view`` here: the mover checks who may
    move what (the fields capability grants the move of a closed table's matches)."""

    required_caps = Cap.SCHEDULE_VIEW

    def post(self, request, *args, **kwargs):
        body = self.body()
        return self.mover(body, "move_column").move_column(self, request, body)


def _int(raw):
    return int(raw) if str(raw).isdigit() else None
