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

from django.db.models import Max
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin, _StageScopedMixin
from core.models import Stage
from soccer import run_state
from soccer.models import Match


def _selectable_stages(league):
    """Stages that should appear in the header selector.

    Excludes stages with no non-bye matches — matches the bye-filter
    used by ``run_state.current_stage_for_league`` so a stage that
    the leaf-redirect view would never pick also never shows up here.
    Ordered by ``Stage.order`` ascending.
    """
    return list(
        Stage.objects.filter(league=league)
        .filter(matches__isnull=False, matches__is_bye=False)
        .distinct()
        .order_by("order")
    )


def _last_updated_at(stage):
    """Return the max Match.updated_at for ``stage``'s matches, or
    ``None`` when the stage has no matches.

    Surfaced as a "Updated Xs ago" header so hosts can tell at a
    glance how fresh the table is.
    """
    if stage is None:
        return None
    return Match.objects.filter(stage=stage).aggregate(m=Max("updated_at"))["m"]


def _host_context(*, tournament, league, stage, run_state_value):
    """Shared context for both host views.

    ``run_state_value`` is named to avoid shadowing the imported
    ``soccer.run_state`` module at call sites that might later need
    to call ``run_state.get_stage_run_state`` from inside this helper.
    """
    return {
        "tournament": tournament,
        "league": league,
        "stage": stage,
        "run_state": run_state_value,
        "stages_for_selector": _selectable_stages(league),
        "last_updated_at": _last_updated_at(stage),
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
                run_state_value=None,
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
                run_state_value=run_state.get_stage_run_state(stage),
            )
        )
        return ctx
