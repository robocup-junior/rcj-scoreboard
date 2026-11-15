"""The inspection hub: one page per sport-neutral tab (Inspections, Checklists, Setup) and the
tabs a sport adds (soccer: Modules). ``?sport=`` keeps one sport's leagues and its sidebar entry.
Only the sports of ``HUB_SPORTS`` are in the hub."""

import datetime

from django.core.exceptions import PermissionDenied
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.picklists import league_filter_groups
from core.roles import Cap
from core.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.ui import tab_items
from inspection.nav import HUB_CAPS, HUB_SPORTS, INSPECTION_TABS, INSPECTIONS_LIST
from inspection.scope import leagues_for
from inspection.sports import can_scan, extra_tabs, scan
from inspection.status import STATUSES, inspected_leagues, rows, select


def _clean_day(raw: str) -> str | None:
    try:
        return datetime.date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def hub_leagues(tournament, sport=""):
    """The tournament's leagues in the hub (of ``sport`` when given)."""
    leagues = League.objects.filter(tournament=tournament, league_type__in=HUB_SPORTS)
    return leagues.filter(league_type=sport) if sport else leagues


def tab_bar(request, tournament, staff, sport, active):
    """The items of ``{% page_tabs %}`` for the tabs the caller may open. The hub's own tabs need
    ``league.configure`` (an inspector gets the first only); a sport's tab needs its own
    capability. Used by the hub's views and by a sport's page that is a tab of it."""
    leagues = list(hub_leagues(tournament, sport))

    def holds(cap) -> bool:
        sports = [sport] if sport else HUB_SPORTS
        return staff.everything or any(cap in staff.caps(None, kind) for kind in sports)

    if holds(Cap.LEAGUE_CONFIGURE):
        spec = list(INSPECTION_TABS)
    elif any(holds(cap) for cap in HUB_CAPS):
        spec = list(INSPECTION_TABS[:1])
    else:
        spec = []
    for kind in dict.fromkeys(league.league_type for league in leagues):
        # A sport's tab is for those who hold its capability in that sport.
        spec += [
            (tab.key, tab.label, tab.view_name)
            for tab in extra_tabs(kind)
            if staff.everything or Cap(tab.cap) in staff.caps(None, kind)
        ]
    return tab_items(request, spec, active, keep=("sport",), slug=tournament.slug)


class InspectionScopeMixin(CapabilityRequiredMixin):
    """The capability and ``?sport=`` every inspection page shares: the hub's tabs and the pages
    below them (checklist editor). The caller must hold the capability in a league of a hub
    sport, so a committee of a sport without inspection has no way in."""

    required_caps = Cap.LEAGUE_CONFIGURE
    #: Any of these opens the page; ``required_caps`` names it in the refusal.
    allowed_caps = (Cap.LEAGUE_CONFIGURE,)

    def has_required_role(self, user, tournament) -> bool:
        return self.staff.everything or any(
            cap in self.staff.caps(None, sport) for sport in HUB_SPORTS for cap in self.allowed_caps
        )

    @cached_property
    def sport(self) -> str:
        sport = self.request.GET.get("sport", "")
        return sport if sport in HUB_SPORTS else ""

    def leagues(self) -> list:
        """The leagues the caller configures inspections in (of ``?sport=``); looked up once."""
        return list(
            leagues_for(
                self.request.user, self.tournament, Cap.LEAGUE_CONFIGURE, self.sport or None
            )
            .filter(league_type__in=HUB_SPORTS)
            .select_related("inspection_setup")
            .order_by("order", "name")
        )

    def sport_query(self) -> str:
        return f"?sport={self.sport}" if self.sport else ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        return ctx


class InspectionTabMixin(InspectionScopeMixin):
    """The tab bar every tab of the hub shares."""

    active_tab = "inspections"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tabs"] = tab_bar(
            self.request, self.tournament, self.staff, self.sport, self.active_tab
        )
        return ctx


class HubView(InspectionTabMixin, TemplateView):
    """The Inspections tab: status and recording of every team, with Due today. Open to
    inspectors too, who see only the sports of their roles and start with Due today on."""

    template_name = "inspection/inspections.html"
    http_method_names = ["get", "head", "options"]
    allowed_caps = HUB_CAPS

    def allowed_sports(self) -> list[str]:
        return [
            sport
            for sport in HUB_SPORTS
            if self.staff.everything or any(cap in self.staff.caps(None, sport) for cap in HUB_CAPS)
        ]

    def is_inspector(self) -> bool:
        """Holds an inspection capability but configures no inspections."""
        return not self.staff.everything and not any(
            Cap.LEAGUE_CONFIGURE in self.staff.caps(None, sport) for sport in HUB_SPORTS
        )

    def scoped_leagues(self) -> list:
        """The leagues of the caller's sports (``?sport=``) where an inspection capability is held."""
        leagues = hub_leagues(self.tournament, self.sport).order_by("order", "name")
        return [
            league
            for league in leagues
            if self.staff.everything or any(cap in self.staff.caps(league) for cap in HUB_CAPS)
        ]

    def filter_spec(self, mine):
        return FilterSpec(
            key=sport_key(INSPECTIONS_LIST, self.sport),
            fields={
                "q": clean_text,
                "league": leagues_cleaner(self.tournament, within=mine),
                "status": lambda raw: raw if raw in dict(STATUSES) else None,
                "day": _clean_day,
                "due": lambda raw: raw if raw == "1" else None,
                "mac": clean_text,
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )

    def scan_sports(self) -> list[str]:
        """The sports of the page that read module QR codes."""
        sports = [self.sport] if self.sport else self.allowed_sports()
        return [sport for sport in sports if can_scan(sport)]

    def get(self, request, *args, **kwargs):
        if self.sport and self.sport not in self.allowed_sports():
            raise PermissionDenied("You do not inspect robots of that sport.")
        return super().get(request, *args, **kwargs)

    def scanned_team(self, raw):
        """``(team pk, "")`` of the robot a module MAC belongs to, or ``(None, why not)``."""
        error = "Nothing here reads module QR codes."
        for sport in self.scan_sports():
            robot, error = scan(sport, self.tournament, raw, self.staff)
            if robot:
                return robot.team_id, ""
        return None, error

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = inspected_leagues(self.scoped_leagues())
        spec = self.filter_spec({league.pk for league in leagues})
        state = resolve_filters(self.request, self.tournament, spec)
        values = dict(state.values)
        # An inspector who has chosen nothing (and keeps none saved) starts on Due today.
        if (
            self.is_inspector()
            and not values
            and not any(name in self.request.GET for name in spec.fields)
            and not self.request.GET.get(spec.clear_param)
        ):
            values["due"] = "1"
            state.values = values
        due = values.get("due") == "1"
        day = datetime.date.fromisoformat(values["day"]) if "day" in values and not due else None
        every_row = rows(self.tournament, leagues, day=day)
        shown = select(
            every_row,
            q=values.get("q", ""),
            leagues=values.get("league"),
            status=values.get("status", ""),
            due=due,
        )
        scan_error = ""
        if values.get("mac") and self.scan_sports():
            team_pk, scan_error = self.scanned_team(values["mac"])
            shown = [row for row in shown if row.team.pk == team_pk]
        texts = {
            "status": dict(STATUSES),
            "due": {"1": "Due today"},
            "day": {values["day"]: values["day"]} if "day" in values else {},
            "mac": {values["mac"]: values["mac"]} if "mac" in values else {},
        }
        ctx.update(
            rows=shown,
            can_scan=bool(self.scan_sports()),
            status_choices=STATUSES,
            league_groups=league_filter_groups(leagues),
            selected_leagues=sorted(lg.pk for lg in values.get("league", [])),
            archived=self.tournament.is_archived,
            has_leagues=bool(leagues),
            scan_error=scan_error,
            **filter_bar_context(
                spec,
                state,
                shown=len(shown),
                total=len(every_row),
                noun="team",
                q_label="Team",
                choices=(
                    ("status", "Status", texts["status"]),
                    ("day", "Day", texts["day"]),
                    ("due", "Show", texts["due"]),
                    ("mac", "Module QR", texts["mac"]),
                ),
            ),
        )
        return ctx
