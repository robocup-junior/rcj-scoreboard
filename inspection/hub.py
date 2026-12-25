"""The inspection hub: one page per sport-neutral tab (Inspections, Checklists, Setup).
``?sport=`` keeps one sport's leagues and its sidebar entry. Only the sports of ``HUB_SPORTS``
are in the hub."""

import datetime

from django.core.exceptions import PermissionDenied
from django.views.generic import TemplateView

from core.models import League
from core.roles import Cap
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.web.sport_pages import SportPagesMixin
from inspection.nav import (
    HUB_CAPS,
    HUB_SPORTS,
    INSPECTION_TABS,
    INSPECTIONS_LIST,
    sports_holding,
)
from inspection.service import tournament_today
from inspection.sports import hooks_for, hooks_of_key
from inspection.status import STATUSES, inspected_leagues, row_count, rows, select

# The days the page can work with: the day's bounds, in any timezone, must not leave datetime's
# range (``?day=9999-12-31`` overflowed there).
_FIRST_DAY = datetime.date.min + datetime.timedelta(days=2)
_LAST_DAY = datetime.date.max - datetime.timedelta(days=2)


def _clean_day(raw: str) -> str | None:
    try:
        day = datetime.date.fromisoformat(raw)
    except ValueError:
        return None
    return day.isoformat() if _FIRST_DAY <= day <= _LAST_DAY else None


def _clean_occasion(raw: str, tournament) -> str | None:
    """``raw`` when it is the key of a match or run of ``tournament``, else None."""
    hooks = hooks_of_key(raw)
    found = hooks.get(raw) if hooks is not None else None
    return raw if found is not None and found.stage.league.tournament_id == tournament.pk else None


def occasion_choices(leagues, day, selected="") -> tuple[str, list[tuple[str, str]]]:
    """The Match filter's label ("Match", "Run", "Match or run") and choices: the matches and
    runs of ``leagues``' teams on ``day``, in time order, named with the league when there are
    several; ``selected`` stays a choice on another day."""
    choices, nouns = [], set()
    for league in leagues:
        hooks = hooks_for(league.league_type)
        nouns.add(hooks.noun)
        prefix = f"{league.abbrev} · " if len(leagues) > 1 else ""
        teams = league.teams.select_related("league__tournament")
        choices += [(o.starts_at, o.key, prefix + o.label) for o in hooks.occasions_on(teams, day)]
    choices.sort(key=lambda c: c[0])  # every occasion of a day has a start time
    out = [(key, label) for _, key, label in choices]
    if selected and selected not in dict(out):
        hooks = hooks_of_key(selected)
        out.insert(0, (selected, hooks.occasion_label(selected) or selected))
    return " or ".join(sorted(nouns)).capitalize() or "Match", out


class InspectionScopeMixin(SportPagesMixin):
    """The capability and ``?sport=`` every inspection page shares: the hub's tabs and the pages
    below them (checklist editor). The caller must hold the capability in a league of a hub
    sport, so a committee of a sport without inspection has no way in."""

    required_caps = Cap.LEAGUE_CONFIGURE
    #: Any of these opens the page; ``required_caps`` names it in the refusal.
    allowed_caps = (Cap.LEAGUE_CONFIGURE,)
    sports = HUB_SPORTS

    def has_required_role(self) -> bool:
        return bool(sports_holding(self.staff, self.allowed_caps))

    def league_rows(self, sport):
        return super().league_rows(sport).select_related("inspection_setup")

    def url(self, name, **kwargs) -> str:
        """A page of the hub in this tournament, keeping ``?sport=``."""
        return super().url(name, **kwargs) + self.sport_query()

    def edit_url(self, pk) -> str:
        """The editor of a checklist of the tournament."""
        return self.url("inspection:checklist_edit", pk=pk)


class InspectionTabMixin(InspectionScopeMixin):
    """The tab bar every tab of the hub shares."""

    active_tab = "inspections"

    @property
    def tabs(self):
        """The tabs the caller may open: the first for anyone who inspects, the others need
        ``league.configure``."""
        sports = [self.sport] if self.sport else HUB_SPORTS
        if sports_holding(self.staff, (Cap.LEAGUE_CONFIGURE,), sports):
            return INSPECTION_TABS
        return INSPECTION_TABS[:1] if sports_holding(self.staff, HUB_CAPS, sports) else ()


class HubView(InspectionTabMixin, TemplateView):
    """The Inspections tab: status and recording of every team, with Due today. Open to
    inspectors too, who see only the sports of their roles and start with Due today on."""

    template_name = "inspection/inspections.html"
    http_method_names = ["get", "head", "options"]
    allowed_caps = HUB_CAPS

    def allowed_sports(self) -> list[str]:
        return sports_holding(self.staff, HUB_CAPS)

    def is_inspector(self) -> bool:
        """Holds an inspection capability but configures no inspections."""
        return not sports_holding(self.staff, (Cap.LEAGUE_CONFIGURE,))

    def scoped_leagues(self) -> list:
        """The leagues of the caller's sports (``?sport=``) where an inspection capability is held."""
        sports = [self.sport] if self.sport else HUB_SPORTS
        leagues = League.objects.filter(tournament=self.tournament, league_type__in=sports)
        return [
            league
            for league in leagues.order_by("order", "name")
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
                "occasion": lambda raw: _clean_occasion(raw, self.tournament),
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )

    def scan_sports(self) -> list[str]:
        """The sports of the page that read module QR codes."""
        sports = [self.sport] if self.sport else self.allowed_sports()
        return [sport for sport in sports if hooks_for(sport).has_scan]

    def get(self, request, *args, **kwargs):
        if self.sport and self.sport not in self.allowed_sports():
            raise PermissionDenied("You do not inspect robots of that sport.")
        return super().get(request, *args, **kwargs)

    def scanned_team(self, raw):
        """``(team pk, "")`` of the robot a module MAC belongs to, or ``(None, why not)``."""
        error = "Nothing here reads module QR codes."
        for sport in self.scan_sports():
            robot, error = hooks_for(sport).scan(self.tournament, raw, self.staff)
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
        chosen = values.get("league")
        shown_leagues = [league for league in leagues if not chosen or league in chosen]
        occasion_label, occasions = occasion_choices(
            shown_leagues, day or tournament_today(self.tournament), values.get("occasion", "")
        )
        scan_error, team_ids = "", None
        if values.get("mac") and self.scan_sports():
            team_pk, scan_error = self.scanned_team(values["mac"])
            team_ids = {team_pk} if team_pk else set()
        shown = select(
            rows(
                self.tournament,
                shown_leagues,
                day=day,
                q=values.get("q", ""),
                team_ids=team_ids,
                occasion_key=values.get("occasion", ""),
            ),
            status=values.get("status", ""),
            due=due,
        )
        texts = {
            "status": dict(STATUSES),
            "due": {"1": "Due today"},
            "day": {values["day"]: values["day"]} if "day" in values else {},
            "mac": {values["mac"]: values["mac"]} if "mac" in values else {},
            "occasion": dict(occasions),
        }
        ctx.update(
            rows=shown,
            can_scan=bool(self.scan_sports()),
            status_choices=STATUSES,
            occasion_choices=occasions,
            occasion_label=occasion_label,
            league_groups=league_filter_groups(leagues),
            selected_leagues=sorted(lg.pk for lg in values.get("league", [])),
            archived=self.tournament.is_archived,
            has_leagues=bool(leagues),
            scan_error=scan_error,
            **filter_bar_context(
                spec,
                state,
                shown=len(shown),
                total=row_count(leagues),
                noun="row",
                q_label="Team",
                choices=(
                    ("status", "Status", texts["status"]),
                    ("occasion", occasion_label, texts["occasion"]),
                    ("day", "Day", texts["day"]),
                    ("due", "Show", texts["due"]),
                    ("mac", "Module QR", texts["mac"]),
                ),
            ),
        )
        return ctx
