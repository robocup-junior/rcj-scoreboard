"""The tournament calendar's JSON endpoints: the data, the drag marks and the writes.

Every write goes through the services the forms use, which take the tournament lock (an archived
tournament answers 423 from the dispatch check, and again from the locked row), with the audit
log and the per-kind confirmations:

* ``calendar/move/`` moves one match: ``soccer.calendar_moves`` evaluates it with the schedule
  checks and ``change_schedule`` writes it; with ``kind: "run"`` it moves a Rescue run
  (``rescue.calendar_moves``);
* ``calendar/swap/`` swaps two matches' slots in one ``swap_match_slots`` call (always asks);
* ``calendar/unplace/`` takes a match (or, ``kind: "run"``, a run) off the calendar;
* ``calendar/shift/`` moves the selected matches of one stage together (``soccer.ripple``), or
  the selected runs;
* ``calendar/event-move/`` moves an event through ``save_team_event``.

Nothing is refused for a soft or hard clash (amber / red): the answer is ``409`` with
``needs_confirm`` and the lines to show; the client asks again with the confirmation. What is
refused (``400``) is what no host could mean, e.g. a table that does not take the league.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import zoneinfo

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.views import View

from core import event_plan, publish_notice, reminders_describe
from core.archive import TournamentArchived, lock_tournament
from core.calendar_moves import event_marks, move_event
from core.calendar_page import build_calendar_data, event_days
from core.concurrency import Stale, check_token
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import Field, Team
from core.roles import Cap
from core.team_event_models import SEAT_ROWS, TeamEvent
from core.team_events import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    can_edit_event,
    editable_leagues,
    event_can_publish,
    event_league_ids,
    publish_events,
    summarise,
    unschedulable_leagues,
)
from rescue import calendar_moves as run_moves
from rescue.models import RescueRun
from soccer import calendar_moves, publishing
from soccer import warnings as registry
from soccer.models import Match
from soccer.schedule_changes import ScheduleChange, ScheduleChangeError, change_schedule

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

    def run(self, raw) -> RescueRun:
        if not str(raw).isdigit():
            raise _BadRequest("Name a run.")
        run = (
            RescueRun.objects.filter(pk=int(raw), stage__league__tournament=self.tournament)
            .select_related("stage__league__tournament", "team", "field", "map")
            .first()
        )
        if run is None:
            raise Http404
        return run

    def may_move_run(self, run) -> bool:
        return Cap.SCHEDULE_EDIT in self.staff.caps(run.stage.league)

    def check_items(self, body, matches=(), events=(), runs=()):
        tokens = body.get("tokens") or {}
        if not isinstance(tokens, dict):
            raise _BadRequest("Send each selected item's token.")
        stale = []
        for kind, rows in (("match", matches), ("event", events), ("run", runs)):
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
        from core.calendar_component import app_page_context, list_html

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
            .prefetch_related(
                "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
            )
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


class CalendarMoveView(_Api):
    """Move one match to a table and start (``schedule.edit`` in its league); with
    ``kind: "run"`` (and ``id``) one Rescue run to a field and start."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        if body.get("kind", "match") == "run":
            return self.move_run(request, body)
        match = self.match(body.get("match"))
        if not self.may_move(match):
            return _json({"error": "You may not move this match."}, 403)
        start = self.local_time(body.get("start"))
        table = Field.objects.filter(
            pk=str(body.get("table", "")), tournament=self.tournament, group=Field.Group.SOCCER
        )
        table = table.first() if str(body.get("table", "")).isdigit() else None
        version = body.get("version")
        if table is None or not isinstance(version, int):
            raise _BadRequest("Name a field and the match's version.")
        check_token(match, version)
        confirm = _confirm(body)
        stage_hint = body.get("stage")
        faded = bool(body.get("faded")) or (
            isinstance(stage_hint, int) and stage_hint != match.stage_id
        )
        changes = [ScheduleChange(match, version, start, table)]
        verdict = calendar_moves.evaluate(changes, confirmed_kinds=confirm["kinds"])
        if verdict.refused:
            return _refuse(verdict.refused, stale=verdict.stale)
        lines = []
        need_faded = faded and not confirm["faded"]
        if need_faded:
            lines.append(
                f"{match.code} belongs to {match.stage.league.abbrev} {match.stage.name}, which "
                "is not what you are working on here. It is only shown faded as context."
            )
        need_strong = bool(verdict.hard) and not _strong_confirmed(verdict, confirm)
        if need_faded or need_strong or verdict.soft:
            return _ask(
                lines + verdict.hard + verdict.soft,
                strong=bool(verdict.hard),
                kinds=verdict.soft_kinds | confirm["kinds"],
                faded=faded,
                accepted=_accepted_keys(verdict),
            )
        try:
            calendar_moves.commit(
                changes, verdict, actor=request.user, confirmed_kinds=confirm["kinds"]
            )
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                return _ask(exc.errors, kinds=exc.confirm_kinds, faded=faded)
            return _refuse(exc.errors, stale=exc.stale)
        return _json({"ok": True, "message": f"Moved {match.code}."})

    def move_run(self, request, body):
        run = self.run(body.get("id"))
        if not self.may_move_run(run):
            return _json({"error": "You may not move this run."}, 403)
        start = self.local_time(body.get("start"))
        raw = str(body.get("table", ""))
        location = (
            Field.objects.filter(pk=int(raw), tournament=self.tournament).first()
            if raw.isdigit()
            else None
        )
        version = body.get("version")
        if location is None or type(version) is not int:
            raise _BadRequest("Name a field and the run's version.")
        check_token(run, version)
        return _write_run(request, run, version, start, location, _confirm(body))


def _write_run(request, run, version, start, location, confirm):
    """Evaluate and write one run's move (or, ``start=None``, its unplace): refused 400, asked
    409 (amber kinds; a played run red), else saved."""
    if start is None:
        verdict = run_moves.RunVerdict(played=run.status in run_moves.PLAYED_STATUSES)
    else:
        verdict = run_moves.evaluate_run_move(run, start, location)
    if verdict.refused:
        return _refuse(verdict.refused)
    if verdict.asks(confirm["kinds"]):
        played = verdict.played and run_moves.PLAYED not in confirm["kinds"]
        return _ask(
            [f"Run {run.pk}: {line}" for line in verdict.lines],
            strong=played,
            kinds=verdict.kinds
            | confirm["kinds"]
            | ({run_moves.PLAYED} if verdict.played else set()),
        )
    try:
        run_moves.commit_run_move(run, version, start, location)
    except TournamentArchived as exc:
        return archived_response(request, exc.tournament)
    except ValidationError as exc:
        return _refuse([m for msgs in exc.message_dict.values() for m in msgs])
    if start is None:
        return _json({"ok": True, "message": f"Run {run.pk} is unscheduled."})
    return _json({"ok": True, "message": f"Moved run {run.pk}."})


class CalendarSwapView(_Api):
    """Swap the slots of two matches in one audited operation. It always asks first."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        a, b = self.match(body.get("a")), self.match(body.get("b"))
        for match in (a, b):
            if not self.may_move(match):
                return _json({"error": f"You may not move {match.code}."}, 403)
        versions = body.get("versions")
        if (
            not isinstance(versions, dict)
            or type(versions.get("a")) is not int
            or type(versions.get("b")) is not int
        ):
            raise _BadRequest("Name both matches' versions.")
        check_token(a, versions["a"])
        check_token(b, versions["b"])
        confirm = _confirm(body)
        try:
            calendar_moves.swap_match_slots_check(a, b)
        except ScheduleChangeError as exc:
            return _refuse(exc.errors, stale=exc.stale)
        changes = calendar_moves.swap_changes(a, b)
        verdict = calendar_moves.evaluate(changes, confirmed_kinds=confirm["kinds"])
        if verdict.refused:
            return _refuse(verdict.refused, stale=verdict.stale)
        faded = bool(body.get("faded")) and not confirm["faded"]
        if (
            not confirm["swap"]
            or (verdict.hard and not _strong_confirmed(verdict, confirm))
            or verdict.soft
            or faded
        ):
            lines = [
                f"{a.code} and {b.code} swap slots: {b.code} goes to {a.field} "
                f"{self._when(a)}, {a.code} to {b.field} {self._when(b)}."
            ]
            if faded:
                lines.append(
                    "One of these matches is not what you are working on here. "
                    "It is only shown faded as context."
                )
            return _ask(
                lines + verdict.hard + verdict.soft,
                strong=bool(verdict.hard),
                kinds=verdict.soft_kinds | confirm["kinds"],
                faded=bool(body.get("faded")),
                swap=True,
                accepted=_accepted_keys(verdict),
            )
        try:
            calendar_moves.commit(
                changes, verdict, actor=request.user, confirmed_kinds=confirm["kinds"], swap=(a, b)
            )
        except ScheduleChangeError as exc:
            if exc.needs_confirm:
                return _ask(exc.errors, kinds=exc.confirm_kinds, swap=True)
            return _refuse(exc.errors, stale=exc.stale)
        return _json({"ok": True, "message": f"Swapped {a.code} and {b.code}."})

    def _when(self, match) -> str:
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        return f"{match.scheduled_start.astimezone(tz):%H:%M}"


class CalendarUnplaceView(_Api):
    """Take one match off the calendar: dropping it back on the fixtures box (``schedule.edit``).
    With ``kind: "run"`` (and ``id``) a run loses its start, as its form allows, and keeps its
    field; a played run asks the red confirmation first.

    A match of another stage than the one the page works on is faded there, so it asks first."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        body = self.body()
        if body.get("kind", "match") == "run":
            run = self.run(body.get("id"))
            if not self.may_move_run(run):
                return _json({"error": "You may not move this run."}, 403)
            version = body.get("version")
            if type(version) is not int:
                raise _BadRequest("Name the run's version.")
            check_token(run, version)
            return _write_run(request, run, version, None, run.field, _confirm(body))
        match = self.match(body.get("match"))
        if not self.may_move(match):
            return _json({"error": "You may not move this match."}, 403)
        version = body.get("version")
        if not isinstance(version, int):
            raise _BadRequest("Name the match's version.")
        check_token(match, version)
        stage_hint = body.get("stage")
        faded = isinstance(stage_hint, int) and stage_hint != match.stage_id
        confirm = _confirm(body)
        assigned = calendar_moves.referee_count(match)
        played = match.is_played
        lines = []
        if faded and not confirm["faded"]:
            lines.append(
                f"{match.code} belongs to {match.stage.league.abbrev} {match.stage.name}, "
                "which is not what you are working on here. Take it off the calendar?"
            )
        if played and registry.PLAYED_MATCH not in confirm["kinds"]:
            lines.append(f"{match.code}: {registry.sentence(registry.PLAYED_MATCH)}")
        if assigned and confirm["referees"] != assigned:
            lines.append(
                calendar_moves.removes_referees_sentence(
                    match, assigned, zoneinfo.ZoneInfo(self.tournament.timezone)
                )
            )
        if lines:
            return _ask(
                lines,
                strong=played and registry.PLAYED_MATCH not in confirm["kinds"],
                kinds=[registry.PLAYED_MATCH] if played else [],
                faded=faded,
                referees=assigned,
            )
        try:
            calendar_moves.unplace_match(
                match,
                version,
                actor=request.user,
                confirmed_referees=confirm["referees"],
                confirmed_played=played,
            )
        except ScheduleChangeError as exc:
            return _refuse(exc.errors, stale=exc.stale)
        return _json({"ok": True, "message": f"{match.code} is unscheduled."})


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
                "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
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


class CalendarShiftView(_Api):
    """Move the selected matches of one stage together by a delta: the drag of a selection
    (``schedule.edit`` in the league). The ripple service (``soccer.ripple``) says what the shift
    collides with: ``preview`` answers per match for the drag, the first real call asks (the
    pop-up on top of the calendar), the confirmed one writes through ``change_schedule`` with the
    problems the user saw accepted. A red level (a team in two places, a played match) needs the
    stronger confirmation. Nothing is refused for a clash."""

    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        from soccer import ripple

        body = self.body()
        minutes = body.get("minutes")
        rows = body.get("matches")
        if type(minutes) is not int or not minutes or minutes % 5:
            raise _BadRequest("Shift by a number of minutes in steps of 5.")
        if body.get("runs") is not None:
            if rows:
                raise _BadRequest("Shift matches and runs separately.")
            return self.shift_runs(request, body, minutes)
        if not isinstance(rows, list) or not rows:
            raise _BadRequest("Select one or more matches.")
        selection = {}
        matches = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get("version")) is not int:
                raise _BadRequest("Send each match with its version.")
            match = self.match(row.get("id"))
            if match.pk in selection:
                raise _BadRequest("Each match only once.")
            if not self.may_move(match):
                return _json({"error": f"You may not move {match.code}."}, 403)
            check_token(match, row["version"])
            selection[match.pk] = row["version"]
            matches.append(match)
        stages = {m.stage_id for m in matches}
        if len(stages) != 1:
            raise _BadRequest("Select matches of one stage.")
        stage = matches[0].stage
        result = ripple.preview(stage, selection, minutes)
        if result.errors:
            return _refuse(result.errors, stale=False)
        if body.get("preview"):
            return _json({"ok": True, "levels": _levels_by_match(result)})
        raw = body.get("confirm")
        raw = raw if isinstance(raw, dict) else {}
        # A move of published matches requires an explicit acknowledgement as well as
        # the signed preview token that records the warnings the user accepted.
        published = sum(1 for m in matches if m.is_published)
        if (
            not raw.get("shift")
            or not isinstance(raw.get("token"), str)
            or not raw["token"]
            or (result.level == registry.RED and not raw.get("strong"))
            or (published and not raw.get("published"))
        ):
            return _ask_shift(result, matches, minutes, self.tournament.timezone, published)
        try:
            data = ripple.load_token(raw["token"])
            current = ripple.load_token(result.token)
            if data["t"] != self.tournament.pk or data["moves"] != current["moves"]:
                raise ScheduleChangeError(
                    ["The selected shift changed. Preview it again."], stale=True
                )
            accepted = {tuple(pair) for pair in data["accepted"]}
            if (
                "warnings" not in data
                or {tuple(row) for row in current["warnings"]}
                - {tuple(row) for row in data["warnings"]}
                or {tuple(pair) for pair in current["accepted"]} - accepted
                or set(dict(current["watched"])) - set(dict(data["watched"]))
                or (current.get("confirm_grid") and not data.get("confirm_grid"))
            ):
                return _ask_shift(result, matches, minutes, self.tournament.timezone, published)
            changes = [
                ScheduleChange(m, selection[m.pk], datetime.datetime.fromisoformat(start), m.field)
                for m in matches
                for pk, _version, start, _field in data["moves"]
                if pk == m.pk
            ]
            change_schedule(
                changes,
                actor=request.user,
                accepted_problems={(pk, kind) for pk, kind in data["accepted"]},
                expected_versions=dict(data["watched"]),
                check_grid=True,
                confirm_grid=data.get("confirm_grid", False),
            )
        except ScheduleChangeError as exc:
            return _refuse(exc.errors, stale=exc.stale)
        count = len(changes)
        return _json(
            {
                "ok": True,
                "message": f"Moved {count} match{'es' if count != 1 else ''} by {minutes} minutes.",
            }
        )

    def shift_runs(self, request, body, minutes):
        """The selected runs, each by ``minutes`` on its own field: ``preview`` answers per run
        for the drag, the first real call asks (amber clashes; a played run red), the call
        confirmed with the ``token`` of what was shown writes them all or none."""
        rows = body.get("runs")
        if not isinstance(rows, list) or not rows:
            raise _BadRequest("Select one or more runs.")
        runs, versions = [], {}
        for row in rows:
            if not isinstance(row, dict) or type(row.get("version")) is not int:
                raise _BadRequest("Send each run with its version.")
            run = self.run(row.get("id"))
            if run.pk in versions:
                raise _BadRequest("Each run only once.")
            if not self.may_move_run(run):
                return _json({"error": f"You may not move run {run.pk}."}, 403)
            if run.start_time is None:
                raise _BadRequest(f"Run {run.pk} has no start to shift.")
            versions[run.pk] = row["version"]
            runs.append(run)
        # Every changed run is named at once (``run:<id>`` tokens), nothing is written.
        self.check_items({"tokens": {f"run:{pk}": v for pk, v in versions.items()}}, runs=runs)
        delta = datetime.timedelta(minutes=minutes)
        verdicts = {
            run.pk: run_moves.evaluate_run_move(
                run, run.start_time + delta, run.field, moving=versions
            )
            for run in runs
        }
        refused = [f"Run {pk}: {line}" for pk, v in verdicts.items() for line in v.refused]
        if refused:
            return _refuse(refused)
        if body.get("preview"):
            levels = {
                str(pk): "red" if v.played else "amber" if v.soft else "ok"
                for pk, v in verdicts.items()
            }
            return _json({"ok": True, "levels": levels})
        warnings = [f"Run {pk}: {line}" for pk, v in verdicts.items() for line in v.lines]
        strong = any(v.played for v in verdicts.values())
        token = hashlib.sha256(
            json.dumps([minutes, sorted(versions.items()), warnings]).encode()
        ).hexdigest()
        raw = body.get("confirm")
        raw = raw if isinstance(raw, dict) else {}
        if not raw.get("shift") or raw.get("token") != token or (strong and not raw.get("strong")):
            tz = zoneinfo.ZoneInfo(self.tournament.timezone)
            first = min(runs, key=lambda r: r.start_time)
            old, new = first.start_time.astimezone(tz), (first.start_time + delta).astimezone(tz)
            count = len(runs)
            head = f"Move {count} run{'s' if count != 1 else ''}: {old:%a %H:%M} → " + (
                f"{new:%a %H:%M}" if old.date() != new.date() else f"{new:%H:%M}"
            )
            if warnings:
                head += f" · {len(warnings)} warning{'s' if len(warnings) != 1 else ''}"
            return _json(
                {
                    "needs_confirm": True,
                    "shift": True,
                    "strong": strong,
                    "head": head,
                    "warnings": warnings,
                    "published": 0,
                    "token": token,
                },
                409,
            )
        try:
            with transaction.atomic():
                for run in runs:
                    run_moves.commit_run_move(
                        run, versions[run.pk], run.start_time + delta, run.field
                    )
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        count = len(runs)
        return _json(
            {
                "ok": True,
                "message": f"Moved {count} run{'s' if count != 1 else ''} by {minutes} minutes.",
            }
        )


def _levels_by_match(result) -> dict[str, str]:
    """``{match pk: "ok" | "amber" | "red"}`` for the drag preview."""
    levels = {m.match.pk: "ok" for m in result.moves}
    for c in result.collisions:
        got = registry.level_of([c.kind]) or "amber"
        if levels[c.match.pk] != "red":
            levels[c.match.pk] = "red" if got == registry.RED else "amber"
    return {str(pk): level for pk, level in levels.items()}


def _ask_shift(result, matches, minutes, tz_name, published=0):
    tz = zoneinfo.ZoneInfo(tz_name)
    first = min(result.moves, key=lambda m: m.old_start)
    old, new = first.old_start.astimezone(tz), first.new_start.astimezone(tz)
    count = len(result.moves)
    warnings = [f"{c.match.code}: {c.message}" for c in result.collisions]
    head = (
        f"Move {count} match{'es' if count != 1 else ''}: {old:%a %H:%M} → {new:%a %H:%M}"
        if old.date() != new.date()
        else f"Move {count} match{'es' if count != 1 else ''}: {old:%a %H:%M} → {new:%H:%M}"
    )
    if warnings:
        head += f" · {len(warnings)} warning{'s' if len(warnings) != 1 else ''}"
    strong = result.level == registry.RED
    return _json(
        {
            "needs_confirm": True,
            "shift": True,
            "strong": strong,
            "head": head,
            "warnings": warnings,
            "published": published,
            "token": result.token,
        },
        409,
    )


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
        from core.team_events import can_see_drafts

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


class CalendarMoveColumnView(_Api):
    """Move matches to another table, the regular gesture (P-C12; CAL-13 b, CAL-14 b, K-7).

    POST ``{target, matches: [ids]}`` (select them and drag them to another column) or
    ``{target, source, since}`` (a table is out from ``since`` on: every match left on it moves),
    with ``move_hours`` (one tick in the one dialog: the table's hours from ``since`` on go to the
    target too; off, only the matches move; the older ``availability`` still works), ``confirm`` (match
    ids whose warnings were accepted) and ``preview`` (judge and roll back). The answer lists
    every match as moved, needs your confirmation or refused, like the old plan table. Anyone who
    may change a league's schedule moves its matches; the fields capability grants the move for
    that table's matches (it is the one who may close the table); the tables' playing times follow
    only for someone who may change them."""

    required_caps = Cap.SCHEDULE_VIEW

    def post(self, request, *args, **kwargs):
        from core.views.calendar import may_write_field
        from core.visibility import Visibility
        from soccer.table_swap import TableSwapError, remaining_matches, run_move, run_swap

        body = self.body()
        soccer_fields = self.tournament.fields.filter(group=Field.Group.SOCCER)
        target = soccer_fields.filter(pk=_int(body.get("target"))).first()
        if target is None:
            raise _BadRequest("Choose the field to move to.")
        confirm = [int(i) for i in body.get("confirm", []) if str(i).isdigit()]
        apply = not body.get("preview")
        staff = self.staff

        def allowed(match):
            caps = staff.caps(match.stage.league)
            if Cap.SCHEDULE_EDIT in caps:
                return True
            return Cap.TOURNAMENT_FIELDS_MANAGE in caps and match.field_id == source_pk

        source = None
        source_pk = None
        try:
            if body.get("matches"):
                ids = [int(i) for i in body["matches"] if str(i).isdigit()]
                matches = list(
                    Match.objects.filter(pk__in=ids, stage__league__tournament=self.tournament)
                    .select_related("stage__league", "field")
                    .order_by("scheduled_start", "pk")
                )
                if apply:
                    self.check_items(body, [m for m in matches if allowed(m)])
                plan = run_move(
                    self.tournament,
                    matches,
                    target,
                    confirm_pks=confirm,
                    actor=request.user,
                    apply=apply,
                    allowed=allowed,
                )
            else:
                source = soccer_fields.filter(pk=_int(body.get("source"))).first()
                if source is None:
                    raise _BadRequest("Choose the field that is out.")
                source_pk = source.pk
                since = self.local_time(body.get("since"))
                if apply:
                    # Exactly what moves (the move leaves cancelled, forfeited and played
                    # matches), and only what this caller's calendar carries a token for:
                    # internal matches of leagues the caller cannot edit are not in the dataset.
                    shown = []
                    for m in remaining_matches(self.tournament, source, since):
                        caps = staff.caps(m.stage.league)
                        hidden = (
                            m.visibility == Visibility.INTERNAL and Cap.SCHEDULE_EDIT not in caps
                        )
                        if allowed(m) and Cap.SCHEDULE_VIEW in caps and not hidden:
                            shown.append(m)
                    self.check_items(body, shown)
                plan = run_swap(
                    self.tournament,
                    source,
                    target,
                    since,
                    mode="move" if body.get("move_hours") else body.get("availability", "none"),
                    confirm_pks=confirm,
                    actor=request.user,
                    apply=apply,
                    allowed=allowed,
                    may_change_availability=may_write_field(staff, source, self.tournament)
                    and may_write_field(staff, target, self.tournament),
                )
        except TableSwapError as exc:
            if "archived" in str(exc).lower():
                return archived_response(request, self.tournament)
            raise _BadRequest(str(exc)) from exc
        return _json(
            {
                "ok": True,
                "applied": apply,
                "target": target.name,
                "availability": plan.availability,
                "moved": [_swap_row(r) for r in plan.of("moved")],
                "confirm": [_swap_row(r) for r in plan.of("confirm")],
                "refused": [_swap_row(r) for r in plan.of("refused")],
            }
        )


def _int(raw):
    return int(raw) if str(raw).isdigit() else None


def _swap_row(row) -> dict:
    return {
        "id": row.match.pk,
        "code": row.match.code,
        "messages": row.messages,
    }
