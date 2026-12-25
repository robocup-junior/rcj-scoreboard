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
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.views import View

from core.archive import lock_tournament
from core.calendar import feed as calendar_feed
from core.calendar.api_replies import (
    BadRequest,
    StaleRefusal,
    json_reply,
    read_confirm,
    refuse,
)
from core.calendar.component import app_page_context, list_html
from core.calendar.hours import tournament_days
from core.calendar.moves import event_marks, move_event
from core.calendar.page import build_calendar_data, league_only, venue_only, window_only
from core.concurrency import FORM_STALE, Stale, check_token, check_tokens, token_matches
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.notifications import reminders, reminders_describe
from core.notifications.reminders_describe import Level, ReminderPanel
from core.publish import notice as publish_notice
from core.publish import state as publish_state
from core.publish.selection import parse_items, publish_selection, publishable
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
from core.views.calendar import clash_notices_html, show_by

MAX_SHIFT_MINUTES = 14 * 1440  # a shift beyond two weeks is a typo, not a schedule change

#: The publish verbs, each with its toast word.
PUBLISH_LABELS = {
    publish_state.PUBLISH: "Published",
    publish_state.UNPUBLISH: "Unpublished",
    publish_state.REPUBLISH: "Republished",
}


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

    def tokens(self, body) -> dict:
        """The posted token of each item, by ``"<kind>:<id>"``."""
        tokens = body.get("tokens") or {}
        if not isinstance(tokens, dict):
            raise BadRequest("Send each selected item's token.")
        return tokens

    def check_items(self, body, **kinds):
        """Every row's token against the posted ones; ``kinds`` are the rows per kind, e.g.
        ``run=[...]``."""
        tokens = self.tokens(body)
        check_tokens(
            (row, tokens.get(f"{kind}:{row.pk}")) for kind, rows in kinds.items() for row in rows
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
        query = request.GET
        if query.get("window"):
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
            data = list_data = venue_only(data)
        elif league_page:
            data = list_data = league_only(data, parse_pk(league_page))
        context = app_page_context(
            self.tournament,
            self.staff,
            request.GET,
            self.url("tournament:calendar"),
            data=data,
            list_data=list_data,
        )
        by_html = render_to_string(
            "calendar/_by_bar.html", {**context, **extra, "tournament": self.tournament}, request
        )
        day_html = render_to_string("calendar/_day_select.html", context, request)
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
        known = {d.isoformat(): d for d in tournament_days(self.tournament)}
        raw = [d for d in self.request.GET.get("days", "").split(",") if d]
        chosen = [known[d] for d in raw if d in known]
        return chosen or list(known.values())

    def span(self):
        def number(name, default):
            minutes = parse_pk(self.request.GET.get(name))
            return minutes if minutes is not None and minutes <= 1440 else default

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
        row = mover.row(self.tournament, request.GET.get("id", ""))
        if not mover.may_move(self.staff, row):
            return json_reply({"error": f"You may not move this {mover.noun}."}, 403)
        return mover.marks(self, row, self.days(), minutes_from, minutes_to)

    def _event(self, raw):
        pk = parse_pk(raw)
        if pk is None:
            raise BadRequest("Name a calendar item.")
        return get_object_or_404(self.tournament.team_events.for_schedule(), pk=pk)


#: The writes on the one item the body names -> the word for them in a refusal. The others
#: (``swap``, ``move_column``) name their items themselves.
ITEM_WRITES = {"move": "move", "unplace": "move", "resolve": "move", "importance": "change"}


class CalendarCommandView(_Api):
    """A write the item kind's mover answers (``core.calendar.feed.Mover``): the route names the
    ``hook``. A write on one item gets the item, once the caller may change it (403) and its
    ``version`` is current (409)."""

    required_caps = Cap.SCHEDULE_EDIT
    hook = ""

    def post(self, request, *args, **kwargs):
        body = self.body()
        mover = self.mover(body, self.hook)
        write = getattr(mover, self.hook)
        if self.hook not in ITEM_WRITES:
            return write(self, body)
        row = mover.row(self.tournament, body.get(mover.id_key))
        if not mover.may_move(self.staff, row):
            verb = ITEM_WRITES[self.hook]
            return json_reply({"error": f"You may not {verb} this {mover.noun}."}, 403)
        if type(body.get("version")) is not int:
            raise BadRequest(f"Name the {mover.noun}'s version.")
        check_token(row, body["version"])
        return write(self, body, row)


class CalendarPublishView(_Api):
    """The publish split button on the calendar and the fixtures page: one verb for the
    selected matches and events (``items: [{kind, id}]``), those the caller may publish
    (``core.publish.selection``)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        verb = body.get("verb")
        placeholders = verb in ("hide_placeholders", "show_placeholders")
        if not placeholders and verb not in tuple(PUBLISH_LABELS):
            raise BadRequest("Choose Publish, Unpublish or a placeholder setting.")
        match_ids, event_ids = parse_items(
            f"{item.get('kind')}:{item.get('id')}"
            for item in body.get("items") or []
            if isinstance(item, dict)
        )
        matches, events = publishable(
            self.staff, self.tournament, match_ids, [] if placeholders else event_ids
        )
        if not matches and not events:
            raise BadRequest("Select at least one item you may publish.")
        notice = body.get("notice", publish_notice.BATCH)
        if notice not in publish_notice.NOTICES:
            raise BadRequest("Choose Send now, Wait for batching or Don't notify.")
        try:
            if placeholders:
                self.check_items(body, match=matches)
                changed = self.mover({"kind": "match"}, "placeholders").placeholders(
                    self.tournament, matches, verb == "hide_placeholders", request.user
                )
                return json_reply(
                    {"ok": True, "message": f"Placeholder settings saved ({changed} changed)."}
                )
            done = publish_selection(
                self.tournament,
                matches,
                events,
                verb,
                tokens=self.tokens(body),
                notice=notice,
                actor=request.user,
            )
        except TeamEventError as exc:
            raise BadRequest(" ".join(exc.errors)) from exc
        text = f"{PUBLISH_LABELS[verb]} {done.matches} match(es)"
        if events:
            text += f" and {len(done.events)} calendar item(s)"
        text += "."
        if done.skipped:
            text += " Skipped: " + "; ".join(done.skipped[:6]) + "."
        return json_reply({"ok": True, "message": text})


class CalendarEventMoveView(_Api):
    """Move one event, keeping its length (anyone who may edit it)."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        event = get_object_or_404(
            self.tournament.team_events.for_schedule(), pk=parse_pk(body.get("event"))
        )
        mine = editable_leagues(self.staff, self.tournament)
        if not can_edit_event(self.staff, event, editable=mine):
            return json_reply({"error": "You may not change this calendar item."}, 403)
        check_token(event, body.get("token"))
        starts_at = self.local_time(body.get("start"))
        # ``from``/``table``: dropped from one of its locations onto another (any group).
        swap_field = None
        if body.get("table") is not None:
            source = next(
                (f for f in event.fields.all() if f.pk == parse_pk(body.get("from"))), None
            )
            target = self.tournament.fields.filter(pk=parse_pk(body.get("table"))).first()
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
        mover = self.mover(body)
        items = body.get(mover.plural)
        if not isinstance(items, list) or not items:
            raise BadRequest(f"Select one or more {mover.plural}.")
        versions = {}
        for item in items:
            if not isinstance(item, dict) or type(item.get("version")) is not int:
                raise BadRequest(f"Send each {mover.noun} with its version.")
            row = mover.row(self.tournament, item.get("id"))
            if row in versions:
                raise BadRequest(f"Each {mover.noun} only once.")
            if not mover.may_move(self.staff, row):
                return json_reply({"error": f"You may not move {mover.name(row)}."}, 403)
            versions[row] = item["version"]
        check_tokens(versions.items())
        return mover.shift(self, body, list(versions), minutes)


class CalendarRemindersView(_Api):
    """The Reminders panel. GET ``?items=match:1,event:2`` returns the levels the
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
        sel = reminders_describe.selection(self.tournament, keys, published_only=published_only)
        return json_reply(ReminderPanel(self.tournament).selected(sel))

    def allowed(self, level, sel) -> str:
        """An empty string, or why the caller may not write there."""
        host = Cap.TOURNAMENT_SETTINGS in self.staff.caps()
        if host:
            return ""
        if level.type in ("discipline", "tournament"):
            return "Only organizers can set reminders for Soccer, Rescue or OnStage or the whole tournament."
        leagues = {s.league_id for s in sel} if level.type == "items" else {level.league_id}
        by_id = {lg.pk: lg for lg in self.tournament.leagues.all()}
        for league_id in leagues:
            if league_id is None or Cap.SCHEDULE_EDIT not in self.staff.caps(by_id[league_id]):
                return "You may not set reminders for items outside the leagues you schedule."
        return ""

    def post(self, request, *args, **kwargs):
        body = self.body()
        sel = reminders_describe.selection(self.tournament, self.keys(body.get("items")))
        verb = body.get("verb", "replace")
        panel = ReminderPanel(self.tournament)
        try:
            level = Level.from_json(self.tournament, body.get("level"))
            entries = reminders_describe.parse_entries(body.get("rows"), panel.tz)
        except reminders.ReminderError as exc:
            raise BadRequest(str(exc)) from exc
        if why := self.allowed(level, sel):
            return json_reply({"error": why, "errors": [why]}, 403)
        if body.get("preview"):
            if verb not in reminders_describe.VERBS:
                raise BadRequest("Choose Replace, Add or Remove.")
            return json_reply({"bullets": panel.describe(level, sel, verb, entries)})
        bullets = panel.describe(level, sel, verb, entries)
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                panel = ReminderPanel(self.tournament)
                current = reminders.edit_token(self.tournament, panel.rules)
                if not token_matches(current, body.get("reminder_token")):
                    return json_reply({"error": FORM_STALE, "stale": True}, 409)
                written = panel.apply(level, sel, verb, entries, request.user)
        except reminders.ReminderError as exc:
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
