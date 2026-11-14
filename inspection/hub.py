"""The inspection hub: one page per sport-neutral tab (Inspections, Checklists, Setup) and the
tabs a sport adds (soccer: Modules). ``?sport=`` keeps one sport's leagues and its sidebar entry.
Only the sports of ``HUB_SPORTS`` are in the hub."""

from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap
from core.ui import tab_items
from inspection.nav import HUB_CAPS, HUB_SPORTS, INSPECTION_TABS
from inspection.scope import leagues_for
from inspection.sports import extra_tabs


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
        spec += [
            (tab.key, tab.label, tab.view_name) for tab in extra_tabs(kind) if holds(Cap(tab.cap))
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
    """The Inspections tab: open to inspectors as well."""

    template_name = "inspection/hub.html"
    http_method_names = ["get", "head", "options"]
    allowed_caps = HUB_CAPS
