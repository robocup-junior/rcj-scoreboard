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

from django.utils import timezone
from django.views.generic import TemplateView

from core.calendar import CalendarContext, build_calendar
from core.mixins import CapabilityRequiredMixin
from core.models import Stage
from core.roles import Cap
from core.saved_filters import FilterSpec, league_cleaner, resolve_filters

VIEWS = {"week": "Week", "day": "Day", "list": "List"}
WEEK_DAYS = 7


def view_cleaner(raw: str) -> str | None:
    return raw if raw in VIEWS else None


def stage_cleaner(tournament):
    def clean(raw: str):
        if not raw.isdigit():
            return None
        return Stage.objects.filter(league__tournament=tournament, pk=int(raw)).first()

    return clean


class CalendarView(CapabilityRequiredMixin, TemplateView):
    """Anyone who may see a schedule somewhere; what they see is cut to their leagues."""

    required_caps = Cap.SCHEDULE_VIEW
    template_name = "calendar/page.html"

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
        days = self.event_days
        if len(days) <= WEEK_DAYS:
            return days
        start = min(self.day, days[-WEEK_DAYS])
        return days[days.index(start) : days.index(start) + WEEK_DAYS]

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
        """Where a tick on the time ruler starts a new block (day view; anyone who can add one)."""
        if self.view_name == "week" or self.tournament.is_archived:
            return None
        editable = Cap.TOURNAMENT_SETTINGS in self.staff.caps() or any(
            Cap.SCHEDULE_EDIT in self.staff.caps(league) for league in self.visible_leagues
        )
        if not editable:
            return None
        params = {"date": self.day.isoformat(), "next": self.request.get_full_path()}
        return self.url("tournament:event_block_create") + "?" + urlencode(params)

    def get_context_data(self, **kwargs):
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
        step = datetime.timedelta(days=1 if self.view_name != "week" else WEEK_DAYS)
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
    """The list view: for each day, each column's items in time order."""
    columns = {c.index + 2: c for c in grid.columns}
    overlays = [p for p in grid.placed if p.item.lane == "*"]
    days = []
    for head in grid.day_heads:
        lanes = []
        for col in range(head.col, head.col + head.span):
            rows = sorted(by_lane.get(col, ()), key=lambda p: p.row)
            if rows:
                lanes.append((columns[col].lane, rows))
        notes = sorted(
            (p for p in overlays if head.col <= p.col < head.col + head.span), key=lambda p: p.row
        )
        days.append((head.day, notes, lanes))
    return days


def _slots_by_day(ctx, slots):
    """Week view: the offered slots as a list per day, each with its place link."""
    from soccer.calendar import place_url

    days = []
    for day in ctx.dates:
        rows = [(slot, place_url(ctx, ctx.pick, slot)) for slot in slots if slot.day == day]
        days.append((day, sorted(rows, key=lambda r: (r[0].start, r[0].field.name))))
    return days
