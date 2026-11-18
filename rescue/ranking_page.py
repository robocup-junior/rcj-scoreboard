"""The Rescue Ranking page: Overall, Runs, Documents and Interviews, per league.

Committee and host only (``league.configure``). Overall weighs the run stages, the Technical
Challenge, the documents and the interviews (``rescue.ranking_overall``); Runs sets, per run
stage, how many of a team's runs count and how (sum, or mean normalized per group); Documents and
Interviews are the shared tabs (``documents.ranking_page``, ``interviews.ranking_page``).
"""

from django.http import Http404
from django.views.generic import TemplateView

from core.models import League
from core.roles import Sport
from documents.ranking_page import DocumentsTabMixin, RankingPageMixin
from interviews.ranking_page import InterviewsTabMixin
from rescue.forms import RescueRankingConfigForm
from rescue.models import RUN_STAGE_TYPES, RescueRankingConfig
from rescue.ranking import compute_ranking
from rescue.ranking_overall import compute_overall, parts_of, save_weights, stage_key, stages_of

TABS = (
    ("overall", "Overall", "rescue:ranking_overall"),
    ("runs", "Runs", "rescue:ranking_runs"),
    ("documents", "Documents", "rescue:ranking_documents"),
    ("interviews", "Interviews", "rescue:ranking_interviews"),
)


class _RescueRanking(RankingPageMixin, TemplateView):
    sport = League.Type.RESCUE
    capability_sport = Sport.RESCUE
    tabs = TABS


class OverallView(_RescueRanking):
    template_name = "rescue/ranking_page/overall.html"
    active_tab = "overall"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            overall = compute_overall(league)
            total = sum((part.weight for part in overall.parts), start=0)
            cards.append({"league": league, "overall": overall, "total": total})
        ctx["cards"] = cards
        return ctx

    def act(self, request, action, league):
        if action != "save_overall" or league is None:
            raise Http404
        error = save_weights(league, request.POST)
        weights = sum(part.weight for part in parts_of(league))
        return error, f"Weights: {weights.normalize():f}% \u2713"


class RunsView(_RescueRanking):
    template_name = "rescue/ranking_page/runs.html"
    active_tab = "runs"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            stages = []
            for stage in stages_of(league):
                if stage.stage_type not in RUN_STAGE_TYPES:
                    continue
                config = RescueRankingConfig.objects.filter(stage=stage).first()
                rows, _mode, best_n = compute_ranking(stage, config=config)
                stages.append(
                    {
                        "stage": stage,
                        "form": RescueRankingConfigForm(
                            instance=config or RescueRankingConfig(stage=stage),
                            prefix=stage_key(stage).replace(":", "-"),
                        ),
                        "rows": rows,
                        "mean": getattr(config, "count_mode", None)
                        == RescueRankingConfig.Counting.MEAN,
                        "best_n": best_n,
                    }
                )
            cards.append({"league": league, "stages": stages})
        ctx["cards"] = cards
        return ctx

    def act(self, request, action, league):
        if action != "save_runs" or league is None:
            raise Http404
        stage = next(
            (
                s
                for s in stages_of(league)
                if s.stage_type in RUN_STAGE_TYPES and str(s.pk) == request.POST.get("stage")
            ),
            None,
        )
        if stage is None:
            raise Http404
        config = RescueRankingConfig.objects.filter(stage=stage).first() or RescueRankingConfig(
            stage=stage
        )
        form = RescueRankingConfigForm(
            request.POST, instance=config, prefix=stage_key(stage).replace(":", "-")
        )
        if not form.is_valid():
            return "; ".join(msg for errors in form.errors.values() for msg in errors), ""
        form.save()
        return None, "Saved"


class DocumentsView(DocumentsTabMixin, _RescueRanking):
    pass


class InterviewsView(InterviewsTabMixin, _RescueRanking):
    pass
