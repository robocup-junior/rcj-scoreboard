"""Host-facing league standings view (#47).

Two entry points:

- ``LeagueStandingsRedirectView`` at ``/leagues/<abbrev>/standings/`` —
  picks the current stage via ``run_state.current_stage_for_league``
  and redirects to the per-stage URL; renders an explicit empty state
  when the league has no reviewable stages yet.
- ``StageStandingsView`` at ``/leagues/<abbrev>/stages/<pk>/standings/`` —
  renders the ranked table for that stage using ``StageRunState``.

Both views are gated by ``PublicOrMemberMixin``: public tournaments
resolve for anonymous users, private tournaments 404 for non-members.
The template partial ``soccer/standings/_table.html`` is structured
for reuse by the public views landing in #30 later — no coupling
required, but no coupling prevented either.
"""

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin, _StageScopedMixin
from core.models import Stage
from soccer import run_state


def _selectable_stages(league):
    """Stages that should appear in the header selector.

    Excludes stages with no matches at all — there's nothing to
    navigate to. Ordered by ``Stage.order`` ascending.
    """
    return list(
        Stage.objects.filter(league=league)
        .filter(matches__isnull=False)
        .distinct()
        .order_by("order")
    )


def _host_context(*, tournament, league, stage, run_state):
    """Shared context for both host views.

    Extracted so that Tasks 6 (stage selector) and 7 (updated-at
    header) can add keys in one place instead of mirroring them
    across ``LeagueStandingsRedirectView``'s empty-state render and
    ``StageStandingsView.get_context_data``.
    """
    return {
        "tournament": tournament,
        "league": league,
        "stage": stage,
        "run_state": run_state,
        "stages_for_selector": _selectable_stages(league),
    }


class LeagueStandingsRedirectView(PublicOrMemberMixin, _LeagueScopedMixin, View):
    """Leaf URL: pick the current stage and redirect, else render empty.

    Uses ``run_state.current_stage_for_league`` so the default stage
    matches issue #48's match-derived "live stage" rule: first stage
    with a scheduled non-bye match, else highest-ordered stage with
    any non-bye matches, else ``None`` (empty state).
    """

    template_name = "soccer/standings/host.html"

    def get(self, request, *args, **kwargs):
        league = self.get_league()
        stage = run_state.current_stage_for_league(league)
        if stage is not None:
            return HttpResponseRedirect(
                reverse(
                    "soccer:stage_standings",
                    kwargs={
                        "slug": self.tournament.slug,
                        "abbrev": league.abbrev,
                        "pk": stage.pk,
                    },
                )
            )
        return render(
            request,
            self.template_name,
            _host_context(
                tournament=self.tournament,
                league=league,
                stage=None,
                run_state=None,
            ),
        )


class StageStandingsView(PublicOrMemberMixin, _StageScopedMixin, TemplateView):
    """Per-stage standings page. Delegates state to
    ``run_state.get_stage_run_state`` so completion + cut semantics
    are shared with the progress view (#49) and advance flow (#51).
    """

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx.update(
            _host_context(
                tournament=self.tournament,
                league=self.get_league(),
                stage=stage,
                run_state=run_state.get_stage_run_state(stage),
            )
        )
        return ctx
