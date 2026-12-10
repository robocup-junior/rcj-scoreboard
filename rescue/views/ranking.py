"""Rescue stage ranking views: the standings page and its print version."""

from django.shortcuts import render
from django.utils import timezone
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue import place_overrides
from rescue.models import RescueRankingConfig
from rescue.ranking import compute_ranking
from rescue.views.guards import _require_rescue_stage, _require_run_stage


def _ranking_context(tournament, stage):
    """Shared standings context for the ranking and print views: the internal stage ranking,
    with the places organizers set by hand."""
    rows, mode, best_n = compute_ranking(
        stage, config=getattr(stage, "rescue_ranking_config", None)
    )
    place_overrides.apply(rows, place_overrides.stage_overrides(stage))
    return {
        "tournament": tournament,
        "league": stage.league,
        "stage": stage,
        "rows": rows,
        "mode": mode,
        "mode_label": RescueRankingConfig.Counting(mode).label,
        "best_n": best_n,
    }


class RescueRankingView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Team standings for a Rescue run stage, internal: the public sees round scores and the
    Overall ranking on the league's standings page once the committee publishes them
    (``rescue.publishing``)."""

    required_caps = Cap.RANKING_VIEW
    template_name = "rescue/ranking.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        return render(request, self.template_name, _ranking_context(self.tournament, stage))


class RescueRankingPrintView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Standalone, chrome-free standings page for Ctrl+P -> "Save as PDF"
    (source: CMS ``admin/rankingPrint/<type>_<rule>.pug``, its own
    dedicated print layout reached from the "Print ranking" button on
    ``admin/games.pug`` -- the source never generates a PDF binary
    server-side for rankings either, only for map scoresheets
    (``helper/scoreSheetPDFLine2.js`` etc.); this mirrors that exactly
    rather than inventing a new server-rendered-PDF code path).

    Same access as :class:`RescueRankingView`."""

    required_caps = Cap.RANKING_VIEW
    template_name = "rescue/ranking_print.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        ctx = _ranking_context(self.tournament, stage)
        ctx["generated_at"] = timezone.now()
        return render(request, self.template_name, ctx)
