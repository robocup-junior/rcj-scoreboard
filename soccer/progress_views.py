"""Stage progress view (#49).

Host-facing at-a-glance board: which matches in a stage are done,
which are outstanding. Grouped by round (Swiss / SE) or group (RR).
Each row links to the match-edit form (#27). Refresh is a plain
GET — no HTMX polling (explicit deferral per #49 spec).

Consumes :mod:`soccer.run_state` for count headers.
"""

from django.views.generic import TemplateView

from core.mixins import EditorRequiredMixin, _StageScopedMixin
from soccer import run_state


class StageProgressView(EditorRequiredMixin, _StageScopedMixin, TemplateView):
    """Per-stage progress board. Editor-only; public equivalent is
    deferred to #30.

    The counts header (``reported`` / ``outstanding``) comes straight
    from :func:`soccer.run_state.get_stage_run_state` so completion
    semantics stay in one place with the standings (#47) and
    advance-stage (#51) views.
    """

    template_name = "soccer/progress.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        rs = run_state.get_stage_run_state(stage)
        ctx["run_state"] = rs
        ctx["reported_count"] = rs.total - rs.blocking_count
        return ctx
