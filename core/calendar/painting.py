"""Painting hours on the calendar: one drag opens or closes a range in several columns, tables
(when each is open) or referees (when each is available), and the page can put it back.

``PaintView`` is the endpoint; what a column is, how its hours are stored and what stands in the
way of closing it is in ``TableColumns`` and ``RefereeColumns``. Hours are naive wall-clock times
in the tournament's time zone; the end of the day is 23:59:59.
"""

from __future__ import annotations

import datetime
import json

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views import View

from core.archive_views import TournamentLockedPostMixin
from core.calendar.availability import AVAILABLE, UNAVAILABLE, Window, paint
from core.calendar.busy import holds
from core.calendar.hours import TournamentHours, store_windows, tournament_days
from core.concurrency import snapshot_token, token_matches
from core.forms.calendar import RESTORE, CalendarPaintForm
from core.mixins import CapabilityRequiredMixin
from core.models import Field, tournament_tz
from core.referees import calendar as rc
from core.scopes import may_write_field
from core.web.nav import safe_next_url


class Columns:
    """The painted columns of one request: ``rows``, by name, those of ``pks`` that exist in the
    tournament. ``load`` reads them again after a write."""

    #: The word of each mode in the message.
    verbs = {}

    def __init__(self, tournament, pks):
        self.tournament, self.pks = tournament, pks
        self.tz = tournament_tz(tournament)
        self.load()

    def load(self) -> None:
        raise NotImplementedError

    def name(self, row) -> str:
        raise NotImplementedError

    def digest(self, row) -> str:
        """What the page holds of the row's hours, to refuse a drag over hours it did not show."""
        raise NotImplementedError

    def windows(self, row, day) -> list[Window]:
        """The hours the row shows on ``day``."""
        raise NotImplementedError

    def stored(self, row, day) -> list[Window] | None:
        """The hours an undo puts back; ``None``: the day follows a default."""
        return self.windows(row, day)

    def write(self, row, day, spans: list[Window] | None) -> None:
        """Make the row's hours on ``day`` exactly ``spans`` (as from ``stored``)."""
        raise NotImplementedError

    def on_days(self, dates) -> str:
        return "on " + ", ".join(f"{d:%a}" for d in dates)

    def check_access(self, staff) -> None:
        """Raises ``PermissionDenied`` when the caller may not paint one of the rows."""

    def question(self, data, answers) -> dict | None:
        """What to ask before painting ``data`` (a clean ``CalendarPaintForm``), as the reply's
        keys, unless ``answers`` (the posted values) settle it."""
        return None

    def finish(self, mode) -> dict:
        """Settle what the painted hours leave outside, once ``rows`` are loaded again:
        ``stranded`` (how many matches and runs stay where they are) and more reply keys."""
        raise NotImplementedError


class TableColumns(Columns):
    """Locations: ``core.calendar.hours`` has the rule of decided and default days."""

    verbs = {AVAILABLE: "open", UNAVAILABLE: "closed"}

    def load(self):
        self.rows = list(
            Field.objects.filter(tournament=self.tournament, pk__in=self.pks)
            .prefetch_related("leagues")
            .order_by("name")
        )
        self.hours = TournamentHours(self.tournament, self.rows)

    def name(self, field):
        return field.name

    def digest(self, field):
        return self.hours.digest(field)

    def windows(self, field, day):
        return self.hours.windows(field, day)

    def stored(self, field, day):
        return self.windows(field, day) if self.hours.decided(field, day) else None

    def write(self, field, day, spans):
        """``None`` lets the day follow the default again. A day not decided yet gets the default
        hours as rows first, so the log shows the change to what the table showed."""
        from soccer.models import FieldAvailability, FieldHoursDay

        if spans is None:
            for model in (FieldHoursDay, FieldAvailability):
                for row in model.objects.filter(field=field, date=day):
                    row.delete()
            return
        if not self.hours.decided(field, day):
            store_windows(field, day, self.hours.default(field, day))
        store_windows(field, day, spans)

    def on_days(self, dates):
        if len(dates) > 1 and set(dates) >= set(tournament_days(self.tournament)):
            return "every day"
        return super().on_days(dates)

    def check_access(self, staff):
        if not all(may_write_field(staff, field, self.tournament) for field in self.rows):
            raise PermissionDenied("You may not change this field's times.")

    def finish(self, mode):
        """``stranded_from`` is ``{table id: {"count", "since"}}``: where the matches that no longer
        fit begin (local ISO time), so the page can offer to move them to another table."""
        stranded, since = 0, {}
        for field in self.rows if mode == UNAVAILABLE else ():
            windows = self._open(field)
            matches = self._stranded_matches(field, windows)
            stranded += len(matches) + sum(
                not _fits(hold.start, hold.end, windows)
                for hold in holds(self.tournament, location_ids=[field.pk])
                if hold.kind == "run"
            )
            if matches:
                first = min(m.scheduled_start for m in matches).astimezone(self.tz)
                since[str(field.pk)] = {
                    "count": len(matches),
                    "since": first.strftime("%Y-%m-%dT%H:%M"),
                }
        return {"stranded": stranded, "stranded_from": since}

    def _open(self, field) -> list[tuple[datetime.datetime, datetime.datetime]]:
        days = {*tournament_days(self.tournament)} | self.hours.decided_days(field)
        return self.hours.spans(field, days=days)

    @staticmethod
    def _stranded_matches(field, windows) -> list:
        """Scheduled matches on the table that no longer fit one of its windows."""
        from soccer.models import Match
        from soccer.schedule.timing import effective_match_duration

        matches = Match.objects.filter(
            field=field, scheduled_start__isnull=False, status=Match.Status.SCHEDULED
        ).select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        return [
            match
            for match in matches
            if not _fits(
                match.scheduled_start,
                match.scheduled_start + effective_match_duration(match),
                windows,
            )
        ]


class RefereeColumns(Columns):
    """Referees: their ``PersonAvailability``. Closing hours over an assigned shift asks first;
    the page answers ``unassign`` (the reply's ``assignment_token``: take exactly those referees
    off) or ``keep=1`` (they stay, flagged)."""

    verbs = {AVAILABLE: "available", UNAVAILABLE: "not available"}

    clashes = ()
    keep = False

    def load(self):
        from soccer.models import Referee

        self.rows = list(
            Referee.objects.filter(tournament=self.tournament, pk__in=self.pks)
            .select_related("person")
            .prefetch_related("person__availability")
            .order_by("person__last_name", "person__first_name")
        )

    def name(self, referee):
        return rc.rname(referee)

    def digest(self, referee):
        return rc.digest(referee)

    def windows(self, referee, day):
        return [
            (_clock(start), _clock(end))
            for start, end in rc.day_windows(referee.person.availability.all(), day, self.tz)
        ]

    def write(self, referee, day, spans):
        rc.write_day(
            referee, day, [(_minutes(start), _minutes(end)) for start, end in spans or []], self.tz
        )

    def question(self, data, answers):
        if data["mode"] != UNAVAILABLE:
            return None
        self.clashes = self._assigned(data["dates"], _minutes(data["start"]), _minutes(data["end"]))
        self.keep = bool(answers.get("keep"))
        token = snapshot_token(
            self.tournament, sorted((c["pk"], c["referee"].pk, c["start"]) for c in self.clashes)
        )
        if not self.clashes or self.keep or token_matches(token, answers.get("unassign")):
            return None
        return {
            "assignment_token": token,
            "assigned": [
                {"referee": rc.rname(c["referee"]), "code": c["code"], "start": c["when"]}
                for c in self.clashes
            ],
            "errors": [
                f"{rc.rname(c['referee'])} is assigned to {c['code']} at {c['when']}."
                for c in self.clashes
            ],
        }

    def finish(self, mode):
        from soccer.models import MatchReferee

        if self.keep:
            return {"stranded": len(self.clashes)}
        if self.clashes:
            MatchReferee.objects.filter(pk__in=[c["pk"] for c in self.clashes]).delete()
        return {"stranded": 0}

    def _assigned(self, dates, start: int, end: int) -> list[dict]:
        """The shifts of the referees that overlap ``[start, end)`` minutes of one of ``dates``."""
        from soccer.models import MatchReferee
        from soccer.schedule.timing import effective_match_duration

        out = []
        for row in MatchReferee.objects.filter(
            referee__in=self.rows, match__scheduled_start__isnull=False
        ).select_related(
            "match__stage__league__tournament__schedule_template",
            "match__stage__league__schedule_overrides",
            "referee",
        ):
            local = row.match.scheduled_start.astimezone(self.tz)
            begins = local.hour * 60 + local.minute
            ends = begins + int(effective_match_duration(row.match).total_seconds() // 60)
            if local.date() in dates and begins < end and start < ends:
                out.append(
                    {
                        "pk": row.pk,
                        "referee": row.referee,
                        "code": row.match.code,
                        "when": f"{local:%H:%M %Z}",
                        "start": local,
                    }
                )
        return out


def _fits(start, end, windows) -> bool:
    return any(opens <= start and end <= closes for opens, closes in windows)


def _clock(minutes: int) -> datetime.time:
    return datetime.time(23, 59, 59) if minutes >= 1440 else datetime.time(*divmod(minutes, 60))


def _minutes(value: datetime.time) -> int:
    return 1440 if value == datetime.time(23, 59, 59) else value.hour * 60 + value.minute


def _spans_json(spans: list[Window] | None) -> list | None:
    if spans is None:
        return None
    return [[f"{start:%H:%M:%S}", f"{end:%H:%M:%S}"] for start, end in spans]


class PaintView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """POST only: paint one range (``CalendarPaintForm``) in every named column, or put earlier
    hours back, all or nothing under the tournament lock. A subclass names the ``columns`` and
    who may paint them.

    The page sends it with ``Accept: application/json`` and gets the message, the new digests and
    an undo payload (the form of the opposite request) back; 409 for stale hours or a question.
    A plain form post redirects with a message."""

    http_method_names = ["post", "options"]
    columns: type[Columns]

    def locked_post(self, request, *args, **kwargs):
        form = CalendarPaintForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            return self.refuse(400, [f"{n}: {e}" for n, errs in form.errors.items() for e in errs])
        data = form.cleaned_data
        mode = data["mode"]
        columns = self.columns(self.tournament, data["fields"])
        if len(columns.rows) != len(data["fields"]):
            raise Http404
        columns.check_access(self.staff)
        stale = [
            columns.name(row)
            for row in columns.rows
            if not token_matches(columns.digest(row), data["digests"].get(str(row.pk)))
        ]
        if stale:
            return self.refuse(
                409,
                [
                    f"The hours of {', '.join(stale)} changed since you loaded the page. "
                    "Nothing was saved."
                ],
            )
        if asked := columns.question(data, request.POST):
            return JsonResponse({"ok": False, **asked}, status=409)
        message, snapshot = self.write(columns, data)
        columns.load()
        digests = {str(row.pk): columns.digest(row) for row in columns.rows}
        left = columns.finish(mode)
        if self.wants_json:
            undo = snapshot and {
                "mode": RESTORE,
                "fields": [row.pk for row in columns.rows],
                "digests": json.dumps(digests),
                "snapshot": json.dumps(snapshot),
            }
            return JsonResponse(
                {"ok": True, "message": message, "undo": undo, "digests": digests, **left}
            )
        messages.success(request, message)
        if stranded := left["stranded"]:
            messages.warning(
                request,
                f"{stranded} {'match or run' if stranded == 1 else 'matches or runs'} now sit "
                "outside the Hours of their field. They stay where they are; move them or add "
                "the time back.",
            )
        return redirect(self.back)

    @staticmethod
    def write(columns, data) -> tuple[str, dict | None]:
        """Write the hours; the message and the snapshot an undo sends back (``None`` for an
        undo)."""
        if data["mode"] == RESTORE:
            for row in columns.rows:
                for day, spans in data["snapshot"].get(str(row.pk), {}).items():
                    columns.write(row, day, spans)
            return "Put the earlier hours back.", None
        start, end, mode, days = data["start"], data["end"], data["mode"], data["dates"]
        snapshot = {
            str(row.pk): {day.isoformat(): _spans_json(columns.stored(row, day)) for day in days}
            for row in columns.rows
        }
        for row in columns.rows:
            for day in days:
                spans = paint(columns.windows(row, day), start=start, end=end, mode=mode)
                columns.write(row, day, spans)
        names = ", ".join(columns.name(row) for row in columns.rows)
        text = f"{columns.verbs[mode]} {start:%H:%M}\u2013{end:%H:%M} {columns.on_days(days)}"
        return f"{names}: {text}", snapshot

    @property
    def wants_json(self) -> bool:
        return "application/json" in self.request.headers.get("Accept", "")

    @property
    def back(self) -> str:
        return safe_next_url(self.request) or self.url("tournament:calendar")

    def refuse(self, status, errors):
        stale = status == 409
        if self.wants_json:
            return JsonResponse({"ok": False, "errors": errors, "stale": stale}, status=status)
        return render(
            self.request,
            "calendar/paint_refused.html",
            {"errors": errors, "back": self.back, "tournament": self.tournament, "stale": stale},
            status=status,
        )
