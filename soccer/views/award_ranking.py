"""The soccer award ranking page (#402) and its settings."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import League
from core.roles import Cap
from soccer.award_ranking import award_ranking, scoring_for


class AwardRankingView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """League x award criteria: public once disclosed, before that for staff who may see
    undisclosed rankings."""

    template_name = "soccer/award_ranking.html"

    def get_context_data(self, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        ctx = super().get_context_data(**kwargs)
        ranking = award_ranking(self.league)
        caps = self.staff.caps(self.league)
        if not ranking.scoring["disclosed"] and Cap.RANKING_VIEW_UNDISCLOSED not in caps:
            raise Http404
        ctx.update(
            {
                "ranking": ranking,
                "can_configure": Cap.DOCS_CONFIGURE in caps,
                "top_points_text": ", ".join(f"{p:g}" for p in ranking.scoring["top_points"]),
            }
        )
        return ctx


class AwardRankingSettingsView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Table 1 conversion and disclosure of the tournament's award ranking."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        current = scoring_for(self.tournament)
        try:
            top = [
                Decimal(p.strip())
                for p in request.POST.get("top_points", "").split(",")
                if p.strip()
            ]
            base = Decimal(request.POST.get("base", current["base"]))
        except InvalidOperation:
            messages.error(request, "Points must be numbers, the first places comma-separated.")
            return self._back()
        if base < 0 or any(p < 0 for p in top):
            messages.error(request, "Points cannot be negative.")
            return self._back()
        self.tournament.award_scoring = {
            "top_points": [float(p) for p in top] or [float(p) for p in current["top_points"]],
            "base": float(base),
            "disclosed": request.POST.get("disclosed") == "on",
        }
        self.tournament.save(update_fields=["award_scoring"])
        messages.success(request, "Award ranking settings saved.")
        return self._back()

    def _back(self):
        return redirect(
            "soccer:award_ranking", slug=self.tournament.slug, abbrev=self.league.abbrev
        )
