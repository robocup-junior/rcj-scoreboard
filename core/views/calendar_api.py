"""The tournament calendar's JSON endpoints: the shared base (``_Api``), the data, the drag
marks, the publish button and the Reminders panel.

Every write goes through the services the forms use, which take the tournament lock (an archived
tournament answers 423 from the dispatch check, and again from the locked row), with the audit
log and the per-kind confirmations. The match writes are in ``core.views.calendar_match_api``,
the event move and the Add events plan in ``core.views.calendar_event_api``.

Nothing is refused for a soft or hard clash (amber / red): the answer is ``409`` with
``needs_confirm`` and the lines to show; the client asks again with the confirmation. What is
refused (``400``) is what no host could mean, e.g. a table that does not take the league.
"""

from __future__ import annotations

import datetime
import json
import zoneinfo

from django.db import transaction
from django.http import Http404, JsonResponse
from django.views import View

from core.archive import TournamentArchived, lock_tournament
from core.calendar.moves import event_marks
from core.calendar.page import build_calendar_data, event_days
from core.concurrency import Stale, check_token
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import Team
from core.notifications import reminders_describe
from core.publish import notice as publish_notice
from core.roles import Cap
from core.team_events.models import TeamEvent
from core.team_events.service import (
    TeamEventError,
    can_edit_event,
    editable_leagues,
    event_league_ids,
)
from core.team_events.writes import event_can_publish, publish_events
from soccer.calendar import moves as calendar_moves
from soccer.models import Match
from soccer.publish import matches as publishing

PUBLISH_LABELS = {
    publishing.PUBLISH: "Published",
    publishing.UNPUBLISH: "Made internal",
    publishing.REPUBLISH: "Republished",
}


def _json(payload, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    return response


class _Api(CapabilityRequiredMixin, View):
    http_method_names = ["get", "post", "options"]

    def body(self) -> dict:
        try:
            data = json.loads(self.request.body or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise _BadRequest("Send a JSON object.")
        return data

    def local_time(self, raw) -> datetime.datetime:
        try:
            moment = datetime.datetime.fromisoformat(str(raw))
        except ValueError as exc:
            raise _BadRequest("Send the time as a local ISO time, e.g. 2027-04-09T09:00.") from exc
        return moment.replace(tzinfo=zoneinfo.ZoneInfo(self.tournament.timezone))

    def match(self, raw) -> Match:
        if not str(raw).isdigit():
            raise _BadRequest("Name a match.")
        match = (
            Match.objects.filter(
                pk=int(raw), stage__league__tournament=self.tournament, is_bye=False
            )
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
                "stage_round",
                "home_team",
                "away_team",
                "field",
            )
            .prefetch_related("match_referees__referee")
            .first()
        )
        if match is None:
            raise Http404
        return match

    def may_move(self, match) -> bool:
        return Cap.SCHEDULE_EDIT in self.staff.caps(match.stage.league) and match.is_reschedulable

    def check_items(self, body, matches=(), events=()):
        tokens = body.get("tokens") or {}
        if not isinstance(tokens, dict):
            raise _BadRequest("Send each selected item's token.")
        stale = []
        for kind, rows in (("match", matches), ("event", events)):
            for row in rows:
                try:
                    check_token(row, tokens.get(f"{kind}:{row.pk}"))
                except Stale as exc:
                    stale.extend(exc.objs)
        if stale:
            raise Stale(*stale)  # every refused item is named, nothing is written

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except (Stale, _StaleRefusal) as exc:
            return _json(
                {
                    "stale": True,
                    "message": str(exc),
                    "state": build_calendar_data(self.tournament, self.staff),
                },
                409,
            )
        except _BadRequest as exc:
            return _json({"error": str(exc), "errors": [str(exc)]}, 400)


class _BadRequest(Exception):
    pass


class CalendarDataView(_Api):
    """The page's data again, for a refresh after a write (``schedule.view``)."""

    required_caps = Cap.SCHEDULE_VIEW

    def get(self, request, *args, **kwargs):
        from core.calendar.component import app_page_context, list_html

        data = build_calendar_data(self.tournament, self.staff)
        context = app_page_context(
            self.tournament,
            self.staff,
            request.GET,
            self.url("tournament:calendar"),
            data=data,
        )
        return _json({**data, "list_html": list_html(context, request)})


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
                return _json({"error": "You may not change this calendar item."}, 403)
            return _json(
                event_marks(event, self.days(), minutes_from=minutes_from, minutes_to=minutes_to)
            )
        match = self.match(request.GET.get("id", ""))
        if not self.may_move(match) or match.stage.league.league_type != "soccer":
            return _json({"error": "You may not move this match."}, 403)
        data = calendar_moves.move_marks(
            match,
            self.days(),
            movable_other=self.may_move,
            minutes_from=minutes_from,
            minutes_to=minutes_to,
        )
        return _json(data)

    def _event(self, raw):
        if not str(raw).isdigit():
            raise _BadRequest("Name a calendar item.")
        event = (
            self.tournament.team_events.filter(pk=int(raw))
            .prefetch_related("leagues", "teams__league", "staff_referees", "staff_users", "fields")
            .first()
        )
        if event is None:
            raise Http404
        return event


def _confirm(body) -> dict:
    confirm = body.get("confirm") or {}
    if not isinstance(confirm, dict):
        raise _BadRequest("confirm must be an object.")
    kinds = confirm.get("kinds") or []
    return {
        "kinds": frozenset(k for k in kinds if isinstance(k, str)),
        "accepted": frozenset(k for k in (confirm.get("accepted") or []) if isinstance(k, str)),
        "faded": bool(confirm.get("faded")),
        "swap": bool(confirm.get("swap")),
        "leagues": bool(confirm.get("leagues")),
        "overlaps": bool(confirm.get("overlaps")),
        "referees": confirm["referees"] if type(confirm.get("referees")) is int else None,
    }


def _accepted_keys(verdict) -> list[str]:
    """The red clashes a verdict shows, as ``"<match pk>:<kind>"`` (what the user is asked about)."""
    return sorted(f"{pk}:{kind}" for pk, kind in verdict.accepted)


def _strong_confirmed(verdict, confirm) -> bool:
    """Red needs the strong confirmation for exactly the clashes the user was shown: one that
    appeared after the question was asked asks again (the same per-kind rule as the amber ones)."""
    return set(_accepted_keys(verdict)) <= confirm["accepted"]


def _ask(lines, *, strong=False, kinds=(), faded=False, swap=False, accepted=(), referees=None):
    return _json(
        {
            "referees": referees,
            "needs_confirm": True,
            "strong": strong,
            "faded": faded,
            "swap": swap,
            "kinds": sorted(kinds),
            "accepted": list(accepted),
            "warnings": lines,
        },
        409,
    )


class _StaleRefusal(Exception):
    """A service refused as stale (a change between the token check and the lock): answered like
    ``Stale``, with ``message`` and ``state``."""


def _refuse(errors, *, stale=False):
    if stale:
        raise _StaleRefusal(errors[0] if errors else "Someone changed this. Nothing was saved.")
    return _json(
        {"error": errors[0] if errors else "Refused.", "errors": list(errors), "stale": stale},
        409 if stale else 400,
    )


class CalendarPublishView(_Api):
    """The publish split button on the calendar and the fixtures page: one verb for the
    selected matches and events (``items: [{kind, id}]``; ``matches: [ids]`` still works), those
    the caller may schedule (``schedule.edit``; an event: the one they may edit, C-CAL-1).
    Events are published through ``publish_events``, which keeps the first-publish welcome mail
    (queued once, whatever mix is published)."""

    required_caps = Cap.SCHEDULE_EDIT
    verbs = (*publishing.ACTIONS, "hide_placeholders", "show_placeholders")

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
            raise _BadRequest("Choose Publish, Make internal or a placeholder setting.")
        ids, event_ids = self.items(body)
        rows = Match.objects.filter(
            pk__in=ids, stage__league__tournament=self.tournament
        ).select_related("stage__league")
        mine = [m.pk for m in rows if Cap.SCHEDULE_EDIT in self.staff.caps(m.stage.league)]
        editable = editable_leagues(self.staff, self.tournament)
        host = Cap.TOURNAMENT_SETTINGS in self.staff.caps()
        events = [
            e
            for e in self.tournament.team_events.filter(pk__in=event_ids).prefetch_related(
                "leagues", "teams__league", "staff_referees", "staff_users", "fields"
            )
            if can_edit_event(self.staff, e, editable=editable)
            # In bulk, only the caller's own leagues (a host: any), as the old page did.
            and (host or event_league_ids(e) & {lg.pk for lg in editable})
        ]
        if verb in ("hide_placeholders", "show_placeholders"):
            events = []
        if not mine and not events:
            raise _BadRequest("Select at least one item you may publish.")
        notice = body.get("notice", publish_notice.BATCH)
        if notice not in publish_notice.NOTICES:
            raise _BadRequest("Choose Send now, Wait for batching or Don't notify.")
        self.check_items(body, [m for m in rows if m.pk in mine], events)
        if verb in (publishing.PUBLISH, publishing.REPUBLISH) and any(
            not event_can_publish(event) for event in events
        ):
            raise _BadRequest("A cancelled draft cannot be published. Nothing was published.")
        changed = 0
        skipped = []
        done_events = []
        try:
            if verb in ("hide_placeholders", "show_placeholders"):
                changed = publishing.set_hide_placeholders(
                    self.tournament, mine, verb == "hide_placeholders", actor=request.user
                )
                return _json(
                    {"ok": True, "message": f"Placeholder settings saved ({changed} changed)."}
                )
            with transaction.atomic():
                changed_ids = []
                if mine:
                    result = publishing.set_visibility(
                        self.tournament, mine, verb, actor=request.user
                    )
                    changed, skipped, changed_ids = (
                        result.changed,
                        result.skipped,
                        result.changed_ids,
                    )
                if events:
                    try:
                        done_events = publish_events(self.tournament, events, verb)
                    except TeamEventError as exc:
                        raise _BadRequest(" ".join(exc.errors)) from exc
            if verb in (publishing.PUBLISH, publishing.REPUBLISH) and (changed or done_events):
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
        return _json({"ok": True, "message": text})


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
        return _json(reminders_describe.panel(self.tournament, keys, published_only=published_only))

    def level(self, raw) -> dict:
        raw = raw if isinstance(raw, dict) else {}
        kind = raw.get("type")
        if kind == "team":
            team = Team.objects.filter(
                pk=raw.get("team") if str(raw.get("team")).isdigit() else 0,
                league__tournament=self.tournament,
            ).first()
            if team is None:
                raise _BadRequest("Choose a team of this tournament.")
            return {"type": "team", "team": team.pk}
        if kind == "league":
            league = self.tournament.leagues.filter(pk=raw.get("league")).first()
            if league is None:
                raise _BadRequest("Choose a league of this tournament.")
            return {"type": "league", "league": league.pk}
        if kind == "discipline":
            if raw.get("discipline") not in TeamEvent.Discipline.values:
                raise _BadRequest("Choose Soccer, Rescue or OnStage.")
            return {"type": "discipline", "discipline": raw["discipline"]}
        if kind in ("items", "tournament"):
            return {"type": kind}
        raise _BadRequest("Choose which level to change.")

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
            raise _BadRequest(str(exc)) from exc
        if why := self.allowed(level, sel):
            return _json({"error": why, "errors": [why]}, 403)
        if body.get("preview"):
            if verb not in reminders_describe.VERBS:
                raise _BadRequest("Choose Replace, Add or Remove.")
            return _json(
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
                written = reminders_describe.apply(
                    self.tournament, level, sel, verb, minutes, user=request.user, at=at
                )
        except reminders_describe.PanelError as exc:
            raise _BadRequest(str(exc)) from exc
        return _json({"ok": True, "written": written, "bullets": bullets})
