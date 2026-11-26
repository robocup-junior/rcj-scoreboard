"""The overall event calendar (#370): one read-only page for the whole event.

``view=week`` shows the tournament's days side by side with a compact band per league;
``view=day`` shows one day with a column per table; ``view=list`` is the same day as an
agenda, for a phone. What is on the page comes from the calendar providers
(``core.calendar.rows``); this view only picks the days, applies the filters and the caller's
visibility, and keeps the view and filters per user (``core.web.saved_filters``).
"""

import datetime
import json
import zoneinfo
from functools import cached_property
from urllib.parse import urlencode

from auditlog.models import LogEntry
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from core.activity.audit import created_changes, log_bulk
from core.archive_views import TournamentLockedPostMixin
from core.calendar.availability import diff, paint
from core.calendar.component import Slice, app_page_context
from core.calendar.hours import TournamentHours, tournament_days
from core.calendar.rows import CalendarContext, build_calendar
from core.forms.calendar import RESTORE, CalendarPaintForm
from core.mixins import CapabilityRequiredMixin
from core.models import Field, Stage
from core.roles import Cap
from core.setup import breaks as breaks_setup
from core.setup import wizard
from core.web.nav import safe_next_url
from core.web.saved_filters import FilterSpec, league_cleaner, resolve_filters

VIEWS = {"week": "Tournament", "day": "Day", "list": "List"}


def may_write_field(staff, field, tournament) -> bool:
    """Whoever may change this table's times: hosts, or the fields capability in every league
    the table serves (a table with no league serves all of them). The Fields pages' rule."""
    if staff.everything:
        return True
    served = {league.pk for league in field.leagues.all()}
    leagues = [lg for lg in tournament.leagues.all() if not served or lg.pk in served]
    return bool(leagues) and all(Cap.TOURNAMENT_FIELDS_MANAGE in staff.caps(lg) for lg in leagues)


def view_cleaner(raw: str) -> str | None:
    return raw if raw in VIEWS else None


def stage_cleaner(tournament):
    def clean(raw: str):
        if not raw.isdigit():
            return None
        return Stage.objects.filter(league__tournament=tournament, pk=int(raw)).first()

    return clean


#: Query parameters that keep the page on the classic renderer: placing a picked match from
#: its slot list. The new calendar does not (until SOFT-1).
CLASSIC_PARAMS = ("pick", "classic")


class CalendarView(CapabilityRequiredMixin, TemplateView):
    """The tournament calendar (the new page, ``calendar/app.html``): days by tables, events,
    chip filters, drag and drop, blocks, selection and a list view. Anyone who may see a
    schedule somewhere; what they see is cut to their leagues. ``?pick=`` (and ``?classic=1``) still
    render the classic page, which placing a match is built on. Hours are painted in the app."""

    required_caps = Cap.SCHEDULE_VIEW
    template_name = "calendar/page.html"

    @cached_property
    def classic(self) -> bool:
        return any(name in self.request.GET for name in CLASSIC_PARAMS)

    def get_template_names(self):
        return [self.template_name if self.classic else "calendar/app.html"]

    @cached_property
    def filter_spec(self) -> FilterSpec:
        return FilterSpec(
            key="calendar",
            fields={
                "view": view_cleaner,
                "league": league_cleaner(self.tournament),
                "stage": stage_cleaner(self.tournament),
            },
        )

    @cached_property
    def filter_state(self):
        return resolve_filters(self.request, self.tournament, self.filter_spec)

    @cached_property
    def event_days(self) -> list[datetime.date]:
        first, last = self.tournament.start_date, self.tournament.end_date
        return [first + datetime.timedelta(days=n) for n in range((last - first).days + 1)]

    @cached_property
    def day(self) -> datetime.date:
        """The day of the day view, and the week window's anchor; today if it is an event day."""
        raw = self.request.GET.get("date", "")
        try:
            wanted = datetime.date.fromisoformat(raw)
        except ValueError:
            wanted = None
        if wanted is None:
            tz = zoneinfo.ZoneInfo(self.tournament.timezone)
            wanted = timezone.now().astimezone(tz).date()
        days = self.event_days
        return wanted if days[0] <= wanted <= days[-1] else days[0]

    @cached_property
    def view_name(self) -> str:
        return self.filter_state.values.get("view", "week")

    @cached_property
    def shown_days(self) -> list[datetime.date]:
        if self.view_name != "week":
            return [self.day]
        return self.event_days

    @cached_property
    def visible_leagues(self) -> list:
        return [
            league
            for league in self.tournament.leagues.all()
            if Cap.SCHEDULE_VIEW in self.staff.caps(league)
        ]

    @cached_property
    def pick(self):
        """The soccer match being placed (``?pick=<code>``), if the caller may place it."""
        code = self.request.GET.get("pick", "")
        if not code:
            return None
        from soccer.models import Match

        match = (
            Match.objects.filter(stage__league__tournament=self.tournament, code=code, is_bye=False)
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
                "home_team",
                "away_team",
            )
            .prefetch_related("match_referees__referee")
            .first()
        )
        if (
            match is None
            or match.status != Match.Status.SCHEDULED
            or self.tournament.is_archived
            or Cap.SCHEDULE_EDIT not in self.staff.caps(match.stage.league)
        ):
            return None
        return match

    def unplaced(self):
        """Matches without a time that the caller may place: the tray beside the grid."""
        from soccer.models import Match

        leagues = [lg for lg in self.visible_leagues if Cap.SCHEDULE_EDIT in self.staff.caps(lg)]
        if not leagues or self.tournament.is_archived:
            return []
        qs = Match.objects.filter(
            stage__league__in=leagues,
            is_bye=False,
            scheduled_start__isnull=True,
            status=Match.Status.SCHEDULED,
        ).select_related("stage__league", "home_team", "away_team")
        values = self.filter_state.values
        if "league" in values:
            qs = qs.filter(stage__league=values["league"])
        if "stage" in values:
            qs = qs.filter(stage=values["stage"])
        # All of them, on one page, in one query (teams and leagues are joined, not fetched per row).
        return list(qs.order_by("stage__league__order", "stage__order", "sequence"))

    def query(self, **overrides) -> str:
        """A link back to this page with some parameters changed (``None`` drops one)."""
        values = self.filter_state.values
        params = {
            "view": self.view_name,
            "date": self.day.isoformat(),
            **({"pick": self.pick.code} if self.pick is not None else {}),
            **({"league": values["league"].pk} if "league" in values else {}),
            **({"stage": values["stage"].pk} if "stage" in values else {}),
            **overrides,
        }
        return "?" + urlencode({k: v for k, v in params.items() if v is not None})

    def block_add_url(self) -> str | None:
        """Where a tick on the time ruler starts a new event (day view; anyone who can add one)."""
        if self.view_name == "week" or self.tournament.is_archived:
            return None
        editable = Cap.TOURNAMENT_SETTINGS in self.staff.caps() or any(
            Cap.SCHEDULE_EDIT in self.staff.caps(league) for league in self.visible_leagues
        )
        if not editable:
            return None
        params = {"date": self.day.isoformat(), "next": self.request.get_full_path()}
        return self.url("tournament:team_event_create") + "?" + urlencode(params)

    def get_context_data(self, **kwargs):
        if not self.classic:
            return self.app_context(**kwargs)
        return self.classic_context(**kwargs)

    def table_slice(self):
        """``?tables=3`` (the field page's link): Hours mode with only those tables shown, and the
        "Full calendar" switch to get everything back. ``None`` for the plain page."""
        raw = self.request.GET.get("tables", "")
        ids = tuple(int(x) for x in raw.split(",") if x.strip().isdigit())
        if not ids:
            return None
        return Slice(tables=ids, events_lane=False, paint=True, toggle=True)

    def app_context(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        in_wizard = wizard.on_step(self.request, self.tournament, "breaks")
        ctx.update(
            app_page_context(
                self.tournament,
                self.staff,
                self.request.GET,
                self.request.get_full_path(),
                compact=in_wizard,
                slice=self.table_slice(),
            )
        )
        if in_wizard and Cap.TOURNAMENT_SETTINGS in self.staff.caps(None):
            ctx["breaks_lines"] = breaks_setup.lines(self.tournament)
        return ctx

    def classic_context(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        values = self.filter_state.values
        league = values.get("league")
        stage = values.get("stage")
        if stage is not None and league is not None and stage.league_id != league.pk:
            stage = None
        leagues = [lg for lg in self.visible_leagues if league is None or lg.pk == league.pk]
        if stage is not None:
            leagues = [lg for lg in leagues if lg.pk == stage.league_id]
        calendar_ctx = CalendarContext(
            tournament=self.tournament,
            tz=zoneinfo.ZoneInfo(self.tournament.timezone),
            view="week" if self.view_name == "week" else "day",
            dates=self.shown_days,
            staff=self.staff,
            leagues=leagues,
            league_filter=league,
            stage=stage,
            pick=self.pick,
            after_place=self.request.path + self.query(pick=None),
            return_to=self.request.get_full_path(),
        )
        grid = build_calendar(calendar_ctx)
        days = self.event_days
        step = datetime.timedelta(days=1)
        prev_day, next_day = self.day - step, self.day + step
        stages = (
            Stage.objects.filter(league__in=self.visible_leagues)
            .select_related("league")
            .order_by("league__order", "order")
        )
        by_lane = {}
        for placed in grid.placed:
            if placed.item.kind != "window" and placed.item.lane != "*":
                by_lane.setdefault(placed.col, []).append(placed)
        slots = [
            slot
            for slot in calendar_ctx.cache.get("soccer_candidates", ())
            if slot.state != "conflict"
        ]
        ctx.update(
            pick=self.pick,
            pick_missing=bool(self.request.GET.get("pick")) and self.pick is None,
            pick_cancel_url=self.query(pick=None),
            pick_slots=_slots_by_day(calendar_ctx, slots) if self.view_name == "week" else [],
            pick_conflicts=sum(
                1
                for slot in calendar_ctx.cache.get("soccer_candidates", ())
                if slot.state == "conflict"
            ),
            unplaced=[(m, self.query(pick=m.code)) for m in self.unplaced()],
            grid=grid,
            view_name=self.view_name,
            view_links=[(key, label, self.query(view=key)) for key, label in VIEWS.items()],
            event_day_count=len(days),
            day_heads=[
                (head, self.query(view="day", date=head.day.isoformat())) for head in grid.day_heads
            ],
            day=self.day,
            shown_days=self.shown_days,
            league_filter=league,
            stage_filter=stage,
            leagues=self.visible_leagues,
            stages=stages,
            can_prev=prev_day >= days[0],
            can_next=next_day <= days[-1],
            prev_url=self.query(date=prev_day.isoformat()),
            next_url=self.query(date=next_day.isoformat()),
            day_links=[(d, self.query(view="day", date=d.isoformat())) for d in days],
            filter_state=self.filter_state,
            agenda=_agenda(grid, by_lane),
            block_add_url=self.block_add_url(),
        )
        return ctx


def _agenda(grid, by_lane):
    """The list view: for each day, one list in time order (start, then field). Whole-day rows
    such as lunch sort before the fields that start at the same time."""
    columns = {c.index + 2: c for c in grid.columns}
    overlays = [p for p in grid.placed if p.item.lane == "*"]
    days = []
    for head in grid.day_heads:
        cols = range(head.col, head.col + head.span)
        entries = [(p, None) for p in overlays if head.col <= p.col < head.col + head.span]
        for col in cols:
            entries.extend((p, columns[col].lane) for p in by_lane.get(col, ()))
        entries.sort(key=lambda e: (e[0].row, e[1] is not None, e[0].col))
        days.append((head.day, entries))
    return days


def _slots_by_day(ctx, slots):
    """Week view: the offered slots as a list per day, each with its place link."""
    from soccer.calendar.provider import place_url

    days = []
    for day in ctx.dates:
        rows = [(slot, place_url(ctx, ctx.pick, slot)) for slot in slots if slot.day == day]
        days.append((day, sorted(rows, key=lambda r: (r[0].start, r[0].field.name))))
    return days


class _PaintWriter(View):
    """Apply one painted range to the hours of one or more tables (or put earlier hours back),
    row by row so the audit log gets every change, under the tournament lock.

    The page sends it with ``Accept: application/json`` and gets the message and an undo
    payload back; a plain form post redirects with a message."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        form = CalendarPaintForm(request.POST, tournament=self.tournament)
        back = safe_next_url(request) or reverse(
            "tournament:calendar", kwargs={"slug": self.tournament.slug}
        )
        wants_json = "application/json" in request.headers.get("Accept", "")
        if not form.is_valid():
            errors = [f"{name}: {e}" for name, errs in form.errors.items() for e in errs]
            return self._refuse(request, back, errors, 400, wants_json)
        data = form.cleaned_data
        fields = list(
            Field.objects.filter(tournament=self.tournament, pk__in=data["fields"])
            .prefetch_related("leagues")
            .order_by("name")
        )
        if len(fields) != len(data["fields"]):
            raise Http404
        for field in fields:
            if not may_write_field(self.staff, field, self.tournament):
                raise PermissionDenied("You may not change this field's times.")
        hours = TournamentHours(self.tournament, fields)
        stale = [f.name for f in fields if hours.digest(f) != data["digests"].get(str(f.pk))]
        if stale:
            return self._refuse(
                request,
                back,
                [
                    f"The hours of {', '.join(stale)} changed since you loaded the page. "
                    "Nothing was saved."
                ],
                409,
                wants_json,
            )
        days = [] if data["mode"] == RESTORE else data["dates"]
        before = {f.pk: {day: self._decided_windows(hours, f, day) for day in days} for f in fields}
        if data["mode"] == RESTORE:
            self._restore(fields, data["snapshot"])
            message = "Put the earlier hours back."
        else:
            # A day that is not decided yet is marked and gets the default hours as rows first,
            # so the painted change is applied to what the table showed (one audit batch).
            self._seed(fields, data["dates"], hours, request.user)
            for field in fields:
                self._paint(field, data)
            message = self._message(fields, data)
        after = TournamentHours(self.tournament, fields)
        after_digests = {f.pk: after.digest(f) for f in fields}
        stranded = sum(self._stranded(f) for f in fields) if data["mode"] == "unavailable" else 0
        if wants_json:
            undo = None
            if data["mode"] != RESTORE:
                # The hours as they were on every painted day (an empty list: no hours then).
                snapshot = {
                    str(f.pk): {
                        day.isoformat(): None
                        if spans is None
                        else [[a.strftime("%H:%M:%S"), b.strftime("%H:%M:%S")] for a, b in spans]
                        for day, spans in before[f.pk].items()
                    }
                    for f in fields
                }
                undo = {
                    "mode": RESTORE,
                    "fields": [f.pk for f in fields],
                    "digests": json.dumps({str(k): v for k, v in after_digests.items()}),
                    "snapshot": json.dumps(snapshot),
                }
            return JsonResponse(
                {
                    "ok": True,
                    "message": message,
                    "stranded": stranded,
                    "stranded_from": self._stranded_from(fields) if stranded else {},
                    "undo": undo,
                    "digests": {str(k): v for k, v in after_digests.items()},
                }
            )
        messages.success(request, message)
        if stranded:
            messages.warning(
                request,
                f"{stranded} match{'es' if stranded != 1 else ''} now sit outside the Hours "
                "of their field. They stay where they are; move them or add the time back.",
            )
        return redirect(back)

    @staticmethod
    def _decided_windows(hours, field, day):
        """The stored hours of a decided day, or ``None`` for a day that follows the default."""
        return hours.windows(field, day) if hours.decided(field, day) else None

    def _seed(self, fields, dates, hours, actor):
        """Mark every day to be painted and give a not yet decided one the default hours as rows.
        A day decided by its rows alone is marked too, so painting away its last hour leaves it
        closed instead of falling back to the default."""
        from soccer.models import FieldAvailability, FieldHoursDay

        rows = []
        for field in fields:
            for day in dates:
                FieldHoursDay.objects.get_or_create(field=field, date=day)
                if hours.decided(field, day):
                    continue
                rows += [
                    FieldAvailability(field=field, date=day, starts_at=start, ends_at=end)
                    for start, end in hours.default(field, day)
                ]
        created = FieldAvailability.objects.bulk_create(rows)
        log_bulk(created, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)

    def _paint(self, field, data):
        from soccer.models import FieldAvailability

        rows = list(FieldAvailability.objects.filter(field=field))
        for day in data["dates"]:
            day_rows = [row for row in rows if row.date == day]
            new = paint(
                [(row.starts_at, row.ends_at) for row in day_rows],
                start=data["start"],
                end=data["end"],
                mode=data["mode"],
            )
            self._write_day(field, day, day_rows, new, FieldAvailability)

    def _restore(self, fields, snapshot):
        from soccer.models import FieldAvailability, FieldHoursDay

        for field in fields:
            rows = list(FieldAvailability.objects.filter(field=field))
            for day, spans in snapshot.get(str(field.pk), {}).items():
                day_rows = [row for row in rows if row.date == day]
                if spans is None:  # the day followed the default before: it does again
                    self._write_day(field, day, day_rows, [], FieldAvailability)
                    for mark in FieldHoursDay.objects.filter(field=field, date=day):
                        mark.delete()
                    continue
                FieldHoursDay.objects.get_or_create(field=field, date=day)
                self._write_day(field, day, day_rows, list(spans), FieldAvailability)

    @staticmethod
    def _write_day(field, day, day_rows, new, model):
        change = diff(day_rows, new)
        for row, (starts_at, ends_at) in change.update:
            row.starts_at, row.ends_at = starts_at, ends_at
            row.save()
        for starts_at, ends_at in change.create:
            model(field=field, date=day, starts_at=starts_at, ends_at=ends_at).save()
        for row in change.delete:
            row.delete()

    def _message(self, fields, data) -> str:
        """ "Table 3, Table 4: closed 12:00-13:00 on Sat" (the undo toast's text)."""
        names = ", ".join(f.name for f in fields)
        verb = "open" if data["mode"] == "available" else "closed"
        every = {d.isoformat() for d in data["dates"]} >= set(
            (self.tournament.start_date + datetime.timedelta(days=n)).isoformat()
            for n in range((self.tournament.end_date - self.tournament.start_date).days + 1)
        )
        days = (
            "every day"
            if every and len(data["dates"]) > 1
            else "on " + ", ".join(f"{d:%a}" for d in data["dates"])
        )
        return f"{names}: {verb} {data['start']:%H:%M}\u2013{data['end']:%H:%M} {days}"

    def _stranded_from(self, fields) -> dict:
        """``{table id: {"count", "since"}}``: where the matches that no longer fit begin (local ISO
        time), so the page can offer to move them to another table (P-C12)."""
        out = {}
        for field in fields:
            rows = self._stranded_matches(field)
            if rows:
                tz = zoneinfo.ZoneInfo(self.tournament.timezone)
                first = min(m.scheduled_start for m in rows).astimezone(tz)
                out[str(field.pk)] = {"count": len(rows), "since": first.strftime("%Y-%m-%dT%H:%M")}
        return out

    def _stranded(self, field) -> int:
        return len(self._stranded_matches(field))

    def _stranded_matches(self, field) -> list:
        """Scheduled matches on the table that no longer fit one of its windows."""
        import datetime as dt
        import zoneinfo

        from soccer.models import Match
        from soccer.schedule.autoplace import effective_match_duration

        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        hours = TournamentHours(self.tournament, [field])
        days = {*tournament_days(self.tournament)} | hours.decided_days(field)
        windows = [
            (dt.datetime.combine(day, a, tzinfo=tz), dt.datetime.combine(day, b, tzinfo=tz))
            for day in days
            for a, b in hours.windows(field, day)
        ]
        matches = Match.objects.filter(
            field=field, scheduled_start__isnull=False, status=Match.Status.SCHEDULED
        ).select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        out = []
        for match in matches:
            end = match.scheduled_start + effective_match_duration(match)
            if not any(ws <= match.scheduled_start and end <= we for ws, we in windows):
                out.append(match)
        return out

    def _refuse(self, request, back, errors, status, wants_json=False):
        if wants_json:
            return JsonResponse({"ok": False, "errors": errors}, status=status)
        return render(
            request,
            "calendar/paint_refused.html",
            {"errors": errors, "back": back, "tournament": self.tournament},
            status=status,
        )


class CalendarPaintView(TournamentLockedPostMixin, CapabilityRequiredMixin, _PaintWriter):
    """POST only. The fields capability, and per table the Fields pages' rule."""

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
