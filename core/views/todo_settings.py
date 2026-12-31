"""To-do settings: a tournament's (its hosts) and the site's (site admins)."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.forms.todo_settings import TodoSettingsForm
from core.mixins import CapabilityRequiredMixin, SiteAdminRequiredMixin, TournamentLockedPostMixin
from core.models import SiteSettings
from core.roles import Cap
from core.setup.todo_rules import rows_of


class _TodoSettings(TemplateView):
    template_name = "todo/settings.html"
    tournament = None

    def get_context_data(self, **kwargs):
        kwargs.setdefault("form", TodoSettingsForm(tournament=self.tournament))
        return super().get_context_data(**kwargs)

    def _save(self, request, back):
        # The site's rows have no parent row to lock; the tournament's POST holds its lock.
        list(rows_of(self.tournament).select_for_update(of=("self",)))
        form = TodoSettingsForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            return self.render_to_response(
                self.get_context_data(form=form), status=409 if form.stale else 400
            )
        form.save(by=request.user)
        messages.success(request, "To-do settings saved.")
        return redirect(back)


class TodoSettingsView(TournamentLockedPostMixin, CapabilityRequiredMixin, _TodoSettings):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            base_template="tournament/_base_tournament.html",
            cancel_url=self.url("tournament:notification_settings"),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        return self._save(request, self.url("tournament:todo_settings"))


class SiteTodoSettingsView(SiteAdminRequiredMixin, _TodoSettings):
    def get_context_data(self, **kwargs):
        return super().get_context_data(
            base_template="base.html", cancel_url=reverse("core:mail_sending"), **kwargs
        )

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        # Two first saves have no row to lock yet: they queue on the site settings.
        SiteSettings.objects.select_for_update().first()
        return self._save(request, reverse("core:todo_settings"))
