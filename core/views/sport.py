"""A sport's overview page, one view for every sport (``rescue:landing``, ``soccer:landing``).

What differs between sports lives in ``core.sports.SPORTS``, not here.
"""

from django.db.models import Count, Prefetch
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.models import Stage
from core.sports import SPORTS_BY_KEY, stage_url, tool_links


class SportOverviewView(PublicOrMemberMixin, TemplateView):
    template_name = "sport/overview.html"
    sport = ""  # a League.Type value, set in the URLconf

    @property
    def capability_sport(self):
        return self.sport

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        slug = self.tournament.slug
        leagues = list(
            self.tournament.leagues.filter(league_type=self.sport)
            .order_by("order", "name")
            .annotate(team_count=Count("teams"))
            .prefetch_related(
                Prefetch("stages", queryset=Stage.objects.order_by("order"), to_attr="ordered")
            )
        )
        for league in leagues:
            caps = self.staff.caps(league)
            for stage in league.ordered:
                stage.url = stage_url(slug, league, stage, caps)
        sport = SPORTS_BY_KEY[self.sport]
        ctx["sport"] = sport
        ctx["tools"] = tool_links(sport, self.staff.caps(sport=self.sport), slug=slug)
        ctx["leagues"] = leagues
        return ctx
