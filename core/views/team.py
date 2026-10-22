"""Team roster and CRUD views. Reads are public-or-member; mutations need ``league.configure``."""

from django.db.models import Q
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.team import TeamForm
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import Team
from core.roles import Cap
from soccer.models import Match


class TeamListView(PublicOrMemberMixin, LeagueScopedMixin, ListView):
    """``can_see_member_fields`` hides mentor / member names (minors' PII) from the public."""

    template_name = "team/list.html"
    context_object_name = "teams"

    def get_queryset(self):
        return self.league.teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_see_member_fields"] = Cap.TEAMS_PII_VIEW in self.staff.caps(self.league)
        return ctx


class TournamentTeamListView(PublicOrMemberMixin, TemplateView):
    """Tournament-wide roster grouped by league; staff rights are per league."""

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
        ctx["teams_by_league"] = [
            (league, league_teams, self.staff.caps(league))
            for league, league_teams in groups.items()
        ]
        # Empty roster: the leagues this user can add a team to (none: create one).
        ctx["leagues"] = (
            []
            if groups
            else [
                league
                for league in self.tournament.leagues.all()
                if Cap.LEAGUE_CONFIGURE in self.staff.caps(league)
            ]
        )
        ctx["total_count"] = len(teams)
        return ctx


class _TeamMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    required_caps = Cap.LEAGUE_CONFIGURE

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
    def counts(self):
        matches = Match.objects.filter(Q(home_team=self.object) | Q(away_team=self.object))
        return self.object.stage_entries.count(), matches.count()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        entries, matches = self.counts()
        in_use = []
        cleanup = []
        if entries:
            in_use.append(f"{entries} stage(s)")
            cleanup.append("its stage entries are withdrawn")
        if matches:
            in_use.append(f"{matches} match(es)")
            cleanup.append("its matches are removed")
        if in_use:
            warning = (
                f"This team is currently in {' and '.join(in_use)}; deletion will be "
                f"blocked until {' and '.join(cleanup)}."
            )
        else:
            warning = "This team has no stage entries or matches; deletion will succeed."
        ctx.update(
            confirm_heading=f"Delete team: {self.object.name}",
            confirm_warning=warning,
            submit_label="Delete team",
        )
        return ctx

    def on_protected(self):
        entries, matches = self.counts()
        reasons = []
        remedies = []
        if entries:
            reasons.append("is entered in one or more stages")
            remedies.append("withdraw its stage entries")
        if matches:
            reasons.append("plays in one or more matches")
            remedies.append("remove its matches")
        if not reasons:
            return super().on_protected()
        return self.refuse(
            f"This team cannot be deleted because it {' and '.join(reasons)}. "
            f"{' and '.join(remedies).capitalize()} first, or delete the stage."
        )
