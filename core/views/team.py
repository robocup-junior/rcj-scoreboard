"""Team roster and CRUD views. Reads are public-or-member; mutations are host-only."""

from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.team import TeamForm
from core.mixins import HostRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import Team
from core.scopes import can_enter_results


class _RosterMixin:
    """``can_see_member_fields`` hides mentor / member names (minors' PII) from the public."""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["can_see_member_fields"] = user.is_authenticated and can_enter_results(
            user, self.tournament
        )
        return ctx


class TeamListView(_RosterMixin, PublicOrMemberMixin, LeagueScopedMixin, ListView):
    template_name = "team/list.html"
    context_object_name = "teams"

    def get_queryset(self):
        return self.league.teams.all()


class TournamentTeamListView(_RosterMixin, PublicOrMemberMixin, TemplateView):
    """Tournament-wide roster grouped by league."""

    template_name = "team/list_all.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        teams = (
            Team.objects.filter(league__tournament=self.tournament)
            .select_related("league")
            .order_by("league__order", "league__abbrev", "name", "id")
        )
        groups: dict = {}
        for team in teams:
            groups.setdefault(team.league, []).append(team)
        ctx["teams_by_league"] = list(groups.items())
        ctx["total_count"] = len(teams)
        return ctx


class _TeamMixin(HostRequiredMixin, LeagueScopedMixin):
    def get_queryset(self):
        # Scoped to the URL league so a pk from another league 404s.
        return self.league.teams.all()

    def get_success_url(self):
        return self.url("tournament:team_list")


class _TeamFormMixin(UniqueRaceMixin, FormPageMixin, _TeamMixin):
    form_class = TeamForm
    integrity_error_message = (
        "A team with this name or start_number already exists in this league. "
        "Try a different value."
    )

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}


class TeamCreateView(_TeamFormMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New team in {self.league.abbrev}"


class TeamUpdateView(_TeamFormMixin, UpdateView):
    def get_form_title(self):
        return f"Edit team: {self.object.name}"


class TeamDeleteView(_TeamMixin, ConfirmDeleteView):
    protected_message = (
        "This team cannot be deleted because it is entered in one or more stages. "
        "Withdraw its stage entries first, or delete the stage."
    )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        entries = self.object.stage_entries.count()
        if entries:
            warning = (
                f"This team is currently in {entries} stage(s); deletion will be "
                "blocked until the stage entries are withdrawn."
            )
        else:
            warning = "This team has no stage entries or matches; deletion will succeed."
        ctx.update(
            confirm_heading=f"Delete team: {self.object.name}",
            confirm_warning=warning,
            submit_label="Delete team",
        )
        return ctx
