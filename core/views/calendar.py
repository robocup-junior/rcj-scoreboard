"""The overall event calendar (#370): one read-only page for the whole event.

``view=week`` shows the tournament's days side by side with a compact band per league;
``view=day`` shows one day with a column per table; ``view=list`` is the same day as an
agenda, for a phone. What is on the page comes from the calendar providers
(``core.calendar``); this view only picks the days, applies the filters and the caller's
visibility, and keeps the view and filters per user (``core.saved_filters``).
"""

import datetime
import zoneinfo
from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.availability import diff, digest, paint
from core.calendar import CalendarContext, build_calendar
from core.calendar_filters import event_state, match_state, parse
from core.calendar_page import build_calendar_data, list_days
from core.forms.calendar import CalendarPaintForm
from core.mixins import CapabilityRequiredMixin
from core.models import Field, Stage
from core.nav import safe_next_url
from core.roles import Cap
from core.saved_filters import FilterSpec, league_cleaner, resolve_filters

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


#: Query parameters that keep the page on the classic renderer: painting a table's playing
#: times, placing a picked match from its slot list. The new calendar does neither.
CLASSIC_PARAMS = ("paint", "pick", "classic")


class CalendarView(CapabilityRequiredMixin, TemplateView):
    """The tournament calendar (the new page, ``calendar/app.html``): days by tables, events,
    chip filters, drag and drop, blocks, selection and a list view. Anyone who may see a
    schedule somewhere; what they see is cut to their leagues. ``?paint=`` and ``?pick=`` (and
    ``?classic=1``) still render the classic page, which those two jobs are built on."""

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
    def paint(self):
        """The table whose playing times are being painted (``?paint=field:<pk>``), if the
        caller may change them."""
        kind, _, pk = self.request.GET.get("paint", "").partition(":")
        if kind != "field" or not pk.isdigit() or self.tournament.is_archived:
            return None
        field = (
            Field.objects.filter(tournament=self.tournament, pk=int(pk))
            .prefetch_related("availability", "leagues")
            .first()
        )
        if field is None or not may_write_field(self.staff, field, self.tournament):
            return None
        return field

    @cached_property
    def view_name(self) -> str:
        if self.paint is not None:
            return "day"  # painting is a one-day, one-table job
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
            **({"paint": f"field:{self.paint.pk}"} if self.paint is not None else {}),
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

    def app_context(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        get = self.request.GET
        data = build_calendar_data(self.tournament, self.staff)
        leagues = {lg["id"]: lg for lg in data["leagues"]}
        teams = {t["id"]: t for t in data["teams"]}
        state = parse(get)
        # Old links: ``?league=<pk>`` meant "only this league".
        if get.get("league", "").isdigit() and int(get["league"]) in leagues:
            for lid in leagues:
                if lid != int(get["league"]):
                    state.chips.setdefault(f"l:{lid}", "hide")
        state.teams &= set(teams)
        days = [d["date"] for d in data["days"]]
        day = get.get("day") or get.get("date") or "tour"
        if get.get("view") == "week":
            day = "tour"
        if day not in days:
            day = "tour"
        view = "list" if get.get("view") == "list" else "calendar"
        level = "blocks" if get.get("detail") == "blocks" else "every"
        rows = list_days(data)
        for day_rows in rows:
            for row in day_rows["rows"]:
                if row["kind"] == "event":
                    row["state"] = event_state(state, row["data"], leagues, teams)
                else:
                    row["state"] = match_state(state, row["data"], leagues)
                row["selected_scope"] = _scope_badge(
                    row.get("data", {}).get("scope"), leagues, teams
                )
            day_rows["shown"] = sum(1 for r in day_rows["rows"] if r["state"] != "hide")
        ctx.update(
            data=data,
            rows=rows,
            filters=state,
            view=view,
            level=level,
            day=day,
            page_state={
                "view": view,
                "level": level,
                "day": day,
                **state.as_dict(),
            },
            disciplines=[
                {**d, "chip": f"d:{d['key']}", "state": state.chip(f"d:{d['key']}")}
                for d in data["disciplines"]
            ],
            league_chips=[
                {**lg, "chip": f"l:{lg['id']}", "state": state.chip(f"l:{lg['id']}")}
                for lg in data["leagues"]
            ],
            team_chips=sorted(
                data["teams"], key=lambda t: (t["id"] not in state.teams, t["name"].casefold())
            ),
            return_to=self.request.get_full_path(),
            total_rows=sum(len(d["rows"]) for d in rows),
        )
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
            paint=self.paint,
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
            paint=self.paint,
            paint_missing=bool(self.request.GET.get("paint")) and self.paint is None,
            paint_digest=digest(self.paint.availability.all()) if self.paint else "",
            paint_cancel_url=self.query(paint=None),
            paint_days=[(d.isoformat(), d, d == self.day) for d in days],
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


def _scope_badge(scope, leagues, teams) -> str:
    """The short scope text of an event row (ALL, SOCCER, IR+IR2, TEAM name, GROUP 3...)."""
    if not scope:
        return ""
    parts = [d.upper() for d in scope["disciplines"]]
    parts += [leagues[i]["abbrev"] for i in scope["leagues"] if i in leagues]
    if len(scope["teams"]) == 1:
        parts.append("TEAM " + teams.get(scope["teams"][0], {}).get("name", ""))
    elif scope["teams"]:
        parts.append(f"GROUP {len(scope['teams'])}")
    return "+".join(parts) if parts else "ALL"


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
    from soccer.calendar import place_url

    days = []
    for day in ctx.dates:
        rows = [(slot, place_url(ctx, ctx.pick, slot)) for slot in slots if slot.day == day]
        days.append((day, sorted(rows, key=lambda r: (r[0].start, r[0].field.name))))
    return days


class _PaintWriter(View):
    """Apply one painted range to one table's playing times, row by row so the audit log
    gets every change, under the tournament lock."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        from soccer.models import FieldAvailability

        form = CalendarPaintForm(request.POST, tournament=self.tournament)
        back = safe_next_url(request) or reverse(
            "tournament:calendar", kwargs={"slug": self.tournament.slug}
        )
        if not form.is_valid():
            errors = [f"{name}: {e}" for name, errs in form.errors.items() for e in errs]
            return self._refuse(request, back, errors, 400)
        data = form.cleaned_data
        field = (
            Field.objects.filter(tournament=self.tournament, pk=data["field"])
            .prefetch_related("leagues")
            .first()
        )
        if field is None:
            raise Http404
        if not may_write_field(self.staff, field, self.tournament):
            raise PermissionDenied("You may not change this table's times.")
        rows = list(FieldAvailability.objects.filter(field=field))
        if digest(rows) != data["digest"]:
            return self._refuse(
                request,
                back,
                ["These times changed since you loaded the page. Nothing was saved."],
                409,
            )
        for day in data["dates"]:
            day_rows = [row for row in rows if row.date == day]
            new = paint(
                [(row.starts_at, row.ends_at) for row in day_rows],
                start=data["start"],
                end=data["end"],
                mode=data["mode"],
            )
            change = diff(day_rows, new)
            for row, (starts_at, ends_at) in change.update:
                row.starts_at, row.ends_at = starts_at, ends_at
                row.save()
            for starts_at, ends_at in change.create:
                FieldAvailability(
                    field=field, date=day, starts_at=starts_at, ends_at=ends_at
                ).save()
            for row in change.delete:
                row.delete()
        verb = "available" if data["mode"] == "available" else "not available"
        messages.success(
            request,
            f"{field.name}: {data['start']:%H:%M} to {data['end']:%H:%M} is now {verb} on "
            f"{len(data['dates'])} day{'s' if len(data['dates']) != 1 else ''}.",
        )
        if data["mode"] == "unavailable" and (n := self._stranded(field)):
            messages.warning(
                request,
                f"{n} match{'es' if n != 1 else ''} on {field.name} now sit outside its playing "
                "times. They stay where they are; move them or add the time back.",
            )
        return redirect(back)

    def _stranded(self, field) -> int:
        """Scheduled matches on the table that no longer fit one of its windows."""
        import datetime as dt
        import zoneinfo

        from soccer.models import FieldAvailability, Match
        from soccer.scheduling import effective_match_duration

        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        windows = [
            (
                dt.datetime.combine(w.date, w.starts_at, tzinfo=tz),
                dt.datetime.combine(w.date, w.ends_at, tzinfo=tz),
            )
            for w in FieldAvailability.objects.filter(field=field)
        ]
        matches = Match.objects.filter(
            field=field, scheduled_start__isnull=False, status=Match.Status.SCHEDULED
        ).select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        count = 0
        for match in matches:
            end = match.scheduled_start + effective_match_duration(match)
            if not any(ws <= match.scheduled_start and end <= we for ws, we in windows):
                count += 1
        return count

    def _refuse(self, request, back, errors, status):
        return render(
            request,
            "calendar/paint_refused.html",
            {"errors": errors, "back": back, "tournament": self.tournament},
            status=status,
        )


class CalendarPaintView(TournamentLockedPostMixin, CapabilityRequiredMixin, _PaintWriter):
    """POST only. The fields capability, and per table the Fields pages' rule."""

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
