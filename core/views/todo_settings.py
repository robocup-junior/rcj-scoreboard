"""To-do settings: a tournament's (its hosts) and the site's (site admins)."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.forms.todo_settings import TodoSettingsForm
from core.mixins import CapabilityRequiredMixin, SiteAdminRequiredMixin, TournamentLockedPostMixin
from core.models import League, User
from core.roles import Cap
from core.setup.todo_rules import kind_of


class TodoSettingsPage(TemplateView):
    """``steps``: only these kinds, on a page about one subject (soccer's Live section)."""

    template_name = "todo/settings.html"
    tournament = None
    steps: tuple[str, ...] = ()

    def get_context_data(self, **kwargs):
        kwargs.setdefault("form", self._form())
        # "When does this appear?" on a to-do: its group is open without the script, too.
        kind = kind_of(self.request.GET.get("kind", ""))
        kwargs["open_group"] = kind.group if kind else ""
        return super().get_context_data(**kwargs)

    def _form(self, data=None):
        return TodoSettingsForm(data, tournament=self.tournament, steps=self.steps, **self.place)

    @property
    def place(self) -> dict:
        """The part of the tournament the page is about: ``{}``, a sport, or a league."""
        return {}

    def _save(self, request, back):
        form = self._form(request.POST)
        if not form.is_valid():
            return self.render_to_response(
                self.get_context_data(form=form), status=409 if form.stale else 400
            )
        form.save(by=request.user)
        messages.success(request, "To-do settings saved.")
        return redirect(back)


class TodoSettingsView(TournamentLockedPostMixin, CapabilityRequiredMixin, TodoSettingsPage):
    """``?where=``: the settings of the whole tournament (none), of its leagues of one sport
    (``soccer``) or of one league (its id)."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    @cached_property
    def leagues(self) -> list:
        return list(self.tournament.leagues.order_by("order", "name"))

    @cached_property
    def place(self) -> dict:
        where = self.request.GET.get("where", "")
        if not where:
            return {}
        if where in {league.league_type for league in self.leagues}:
            return {"sport": where}
        league = next((league for league in self.leagues if str(league.pk) == where), None)
        if league is None:
            raise Http404("No such league in this tournament.")
        return {"league": league}

    def get_context_data(self, **kwargs):
        used = {league.league_type for league in self.leagues}
        sports = [(value, label) for value, label in League.Type.ordered_choices() if value in used]
        return super().get_context_data(
            where=self.request.GET.get("where", ""),
            places=[
                ("", "Whole tournament"),
                ("Sports", [(value, f"{label}, all leagues") for value, label in sports]),
                ("Leagues", [(lg.pk, f"{lg.name} ({lg.abbrev})") for lg in self.leagues]),
            ]
            if self.leagues
            else [],
            base_template="tournament/_base_tournament.html",
            cancel_url=self.url("tournament:notification_settings"),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        return self._save(request, self.request.get_full_path())


class SiteTodoSettingsView(SiteAdminRequiredMixin, TodoSettingsPage):
    def get_context_data(self, **kwargs):
        return super().get_context_data(
            base_template="base.html", cancel_url=reverse("core:mail_sending"), **kwargs
        )

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        # The site has no row of its own to lock, but always a site admin: one save at a time.
        User.objects.select_for_update().filter(is_superuser=True).order_by("pk").first()
        return self._save(request, reverse("core:todo_settings"))
