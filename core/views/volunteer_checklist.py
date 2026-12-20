"""A volunteer's checklist page (``core.people.checklist``)."""

from django.views.generic import TemplateView

from core.mixins import LoginRequiredVisibleMixin
from core.people.checklist import DONE, checklist


class VolunteerChecklistView(LoginRequiredVisibleMixin, TemplateView):
    """``/t/<slug>/volunteer/checklist/``: what the tournament needs from the signed-in person,
    step by step, with what each step unlocks and a way to ask about it."""

    template_name = "people/volunteer_checklist.html"

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # first: a missing slug must answer like a private one
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = checklist(self.tournament, self.request.user)
        ctx.update(rows=rows, done=sum(row["state"] == DONE for row in rows))
        return ctx
