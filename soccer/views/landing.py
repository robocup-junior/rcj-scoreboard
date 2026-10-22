"""The Soccer overview: the sport's shared tools, then its leagues.

The soccer counterpart of ``rescue:landing``; the sidebar's Soccer group links here.
"""

from django.db.models import Count
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.models import League
from core.roles import Sport


class SoccerLandingView(PublicOrMemberMixin, TemplateView):
    capability_sport = Sport.SOCCER  # ``caps`` gates the soccer-only tools
    template_name = "soccer/landing.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["leagues"] = (
            self.tournament.leagues.filter(league_type=League.Type.SOCCER)
            .annotate(
                team_count=Count("teams", distinct=True),
                stage_count=Count("stages", distinct=True),
            )
            .order_by("order", "name")
        )
        return ctx
