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

from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin, _StageScopedMixin


class LeagueStandingsRedirectView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """Leaf URL: pick a default stage and redirect, else empty state.

    Task 2 implements the redirect + empty-state logic. Task 1
    leaves the view as a minimal 200 so permissions plumbing can be
    tested independently.
    """

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = None
        ctx["run_state"] = None
        return ctx


class StageStandingsView(PublicOrMemberMixin, _StageScopedMixin, TemplateView):
    """Per-stage standings page. Consumes ``StageRunState`` in Task 3.

    Task 1 provides the minimum required to satisfy permissions
    tests: resolves stage + league, renders the empty host template.
    """

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        ctx["run_state"] = None
        return ctx
