"""League standings: a leaf URL redirecting to the current stage, and the per-stage table."""

from django.db.models import Count, Max, Q
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.mixins import LeagueScopedMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin
from core.models import Stage
from soccer import run_state
from soccer.models import Match


def _selectable_stages(league, current_stage=None):
    """Stages with a non-bye match (standings are public, never gated by publication); the
    page's own stage is always kept."""
    stages = list(
        Stage.objects.filter(league=league)
        .annotate(nonbye_match_count=Count("matches", filter=Q(matches__is_bye=False)))
        .exclude(nonbye_match_count=0)
        .order_by("order")
    )
    if current_stage is not None and current_stage not in stages:
        stages = sorted([*stages, current_stage], key=lambda s: s.order)
    return stages


def _standings_context(league, stage):
    """Page context; ``stage`` is ``None`` on the empty state of a league with no stages yet."""
    context = {
        "stage": stage,
        "run_state": None,
        "has_results": False,
        "stages_for_selector": _selectable_stages(league, stage),
        "last_updated_at": None,
        "goal_diff_cap": league.goal_diff_cap if league.league_type == "soccer" else None,
    }
    if context["goal_diff_cap"] is not None:
        cap = context["goal_diff_cap"]
        context["cap_example"] = f"{cap + 5}:3 counts as {cap + 3}:3"
    if stage is not None:
        state = run_state.get_stage_run_state(stage)
        context["run_state"] = state
        context["has_results"] = any(state.by_status.get(s) for s in Match.REPORTED_STATUSES)
        matches = Match.objects.filter(stage=stage)
        context["last_updated_at"] = matches.aggregate(m=Max("updated_at"))["m"]
    return context


class LeagueStandingsRedirectView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """Redirect to the league's current stage, or render the empty state when it has none."""

    template_name = "soccer/standings/host.html"

    def get(self, request, *args, **kwargs):
        stage = run_state.current_stage_for_league(self.league)
        if stage is not None:
            return redirect(self.url("soccer:stage_standings", pk=stage.pk))
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(**_standings_context(self.league, None), **kwargs)


class StageStandingsView(PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(**_standings_context(self.league, self.stage), **kwargs)
