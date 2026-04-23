"""Advance-stage flow (#51).

Three host-facing views that wrap the existing auto-seed, single-elim
fixture generator, and auto-placement services into a single guided
pipeline:

- :class:`AdvancePreviewView` (GET) renders the source-stage standings
  with cut markers + under-supply / tie-at-cut warnings. Embeds a
  signed cut-snapshot token on tie-at-cut.
- :class:`AdvanceConfirmView` (POST) runs the three services in order.
  Each service already wraps itself in ``transaction.atomic``, so a
  failure in step 2 or 3 leaves step 1's writes committed — exactly the
  rollback model the issue AC calls for.
- :class:`AdvanceReportView` (GET) renders the captured per-step
  results (seed counts, fixtures generated, placement summary). The
  session payload is popped after render so a stale report can't
  leak into later direct GETs.

All three views are ``HostRequiredMixin``-gated. Editors and public
viewers see 403 / redirect per the shared mixin contract.
"""

from django.http import HttpResponse
from django.views.generic import TemplateView, View

from core.mixins import HostRequiredMixin, _StageScopedMixin


class AdvancePreviewView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/preview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        return ctx


class AdvanceConfirmView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        # Replaced in Task 5.
        return HttpResponse(status=501)


class AdvanceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        return ctx
