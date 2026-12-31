"""To-do settings: a tournament's (its hosts) and the site's (site admins)."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.concurrency import FORM_STALE
from core.forms.todo_settings import TodoSettingsForm
from core.mixins import CapabilityRequiredMixin, SiteAdminRequiredMixin, TournamentLockedPostMixin
from core.roles import Cap
from core.setup.todo_rules import rows_of


class TodoSettingsPage(TemplateView):
    """``steps``: only these kinds, on a page about one subject (soccer's Live section)."""

    template_name = "todo/settings.html"
    tournament = None
    steps: tuple[str, ...] = ()

    def get_context_data(self, **kwargs):
        kwargs.setdefault("form", self._form())
        return super().get_context_data(**kwargs)

    def _form(self, data=None):
        return TodoSettingsForm(data, tournament=self.tournament, steps=self.steps)

    def _save(self, request, back):
        # The site's rows have no parent row to lock; the tournament's POST holds its lock.
        list(rows_of(self.tournament).select_for_update(of=("self",)))
        form = self._form(request.POST)
        if not form.is_valid():
            return self.render_to_response(
                self.get_context_data(form=form), status=409 if form.stale else 400
            )
        try:
            with transaction.atomic():
                form.save(by=request.user)
        except IntegrityError:  # two first saves of the site at once: no row to lock yet
            form.add_error(None, ValidationError(FORM_STALE, code="stale"))
            return self.render_to_response(self.get_context_data(form=form), status=409)
        messages.success(request, "To-do settings saved.")
        return redirect(back)


class TodoSettingsView(TournamentLockedPostMixin, CapabilityRequiredMixin, TodoSettingsPage):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            base_template="tournament/_base_tournament.html",
            cancel_url=self.url("tournament:notification_settings"),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        return self._save(request, self.url("tournament:todo_settings"))


class SiteTodoSettingsView(SiteAdminRequiredMixin, TodoSettingsPage):
    def get_context_data(self, **kwargs):
        return super().get_context_data(
            base_template="base.html", cancel_url=reverse("core:mail_sending"), **kwargs
        )

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return self._save(request, reverse("core:todo_settings"))
