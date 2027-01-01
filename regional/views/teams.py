"""Teams of a region: a mentor registers one and its institution's admins confirm it."""

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic.edit import FormView

from regional import founding, institutions, invitations, notices
from regional.forms.founding import profile_values
from regional.forms.teams import TeamForm
from regional.models import Institution, StandInTeam
from regional.views.base import OpenRegionMixin


def with_confirm(teams, user) -> list:
    """The teams for a page, each saying whether ``user`` ``may_confirm`` it and, in
    ``vote_bar``, why it has no vote yet (empty when it has one)."""
    teams = list(teams)
    schools = institutions.with_admins(
        Institution.objects.filter(pk__in={team.institution_id for team in teams})
    ).in_bulk()
    for team in teams:
        team.institution = schools[team.institution_id]
        team.may_confirm = institutions.may_confirm_team(team, user)
        team.vote_bar = institutions.vote_bar(team)
        team.unclaimed = not institutions.admins_of(team.institution)
    return teams


class TeamAddView(OpenRegionMixin, FormView):
    template_name = "regional/team_form.html"
    form_class = TeamForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "region": self.region,
            "person": None if self.standing.member else self.request.user,
        }

    def form_valid(self, form):
        user, data = self.request.user, form.cleaned_data
        typed, email = data["new_institution"], data["new_institution_email"]
        refusal = ""
        with transaction.atomic():
            team = form.save(commit=False)
            team.region = self.region
            team.mentor = user
            if typed:
                team.institution = institutions.add_unclaimed(self.region, typed, user)
            team.save()
            if self.standing.member is None:
                founding.ensure_member(self.region, user, profile_values(data))
            notices.tell(
                institutions.admins_of(team.institution),
                f"{team.name} was registered as a team of {team.institution.name}. Confirm it "
                f"on the page of {self.region.name}.",
                by=user,
            )
            if email:
                # The team stays registered when the invitation is refused.
                try:
                    invitations.invite(
                        self.region,
                        user,
                        email,
                        invitations.INSTITUTION_ADMIN,
                        institution=team.institution,
                    )
                except invitations.Refused as exc:
                    refusal = str(exc)
        if refusal:
            messages.success(self.request, f"{team.name} is registered.")
            messages.error(self.request, refusal)
        elif email:
            messages.success(
                self.request, f"{team.name} is registered. An invitation went to {email}."
            )
        elif typed:
            messages.success(
                self.request,
                f"{team.name} is registered. It gets its vote when somebody has claimed "
                f"{typed}, a site admin has confirmed it, and it has confirmed the team.",
            )
        else:
            messages.success(
                self.request,
                f"{team.name} is registered. It counts once {team.institution.name} has "
                "confirmed it.",
            )
        return redirect("regional:region", slug=self.region.slug)


class TeamConfirmView(View):
    """One of the institution's admins (or a site admin) says the team is theirs."""

    http_method_names = ["post"]

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.team = get_object_or_404(
            StandInTeam.objects.select_related("institution", "region", "mentor"),
            pk=kwargs["pk"],
            region__slug=kwargs["slug"],
        )
        if not institutions.may_confirm_team(self.team, request.user):
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        team = self.team
        if not team.confirmed_at:
            institutions.confirm_team(team, request.user)
            messages.success(request, f"Confirmed {team.name}.")
        return redirect("regional:region", slug=team.region.slug)
