"""Views for the soccer robot inspection feature."""

from django.contrib import messages
from django.urls import reverse
from django.views.generic import FormView

from core.mixins import HostRequiredMixin, _LeagueScopedMixin
from soccer.inspection_forms import LeagueInspectionProfileForm
from soccer.models import LeagueInspectionProfile


class LeagueInspectionProfileView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Create or edit a league's inspection profile. Host-only (config)."""

    template_name = "soccer/inspection/profile_form.html"
    form_class = LeagueInspectionProfileForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = LeagueInspectionProfile.objects.filter(
            league=self.get_league()
        ).first()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        return ctx

    def form_valid(self, form):
        profile = form.save(commit=False)
        profile.league = self.get_league()
        profile.save()
        messages.success(self.request, "Inspection profile saved.")
        return super().form_valid(form)

    def get_success_url(self):
        # TODO(phase5): redirect to inspection dashboard
        # (soccer:inspection_dashboard) once that view/URL exists. For now the
        # dashboard URL is not yet wired, so send the Host back to the league
        # detail page to keep this view self-contained.
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )
