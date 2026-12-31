"""Teams of a region: a mentor registers one and its institution confirms it."""

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic.edit import FormView

from regional import founding, institutions
from regional.forms.founding import profile_values
from regional.forms.teams import TeamForm
from regional.models import StandInTeam
from regional.views.base import OpenRegionMixin


class TeamAddView(OpenRegionMixin, FormView):
    template_name = "regional/team_form.html"
    form_class = TeamForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "region": self.region,
            "with_profile": self.standing.member is None,
        }

    def form_valid(self, form):
        user = self.request.user
        with transaction.atomic():
            team = form.save(commit=False)
            team.region = self.region
            team.mentor = user
            team.save()
            if self.standing.member is None:
                founding.ensure_member(self.region, user, profile_values(form.cleaned_data))
            founding.tell(
                [team.institution.account],
                f"{team.name} was registered as a team of {team.institution.name}. Confirm it "
                f"on the page of {self.region.name}.",
                by=user,
            )
        messages.success(
            self.request,
            f"{team.name} is registered. It counts once {team.institution.name} has confirmed it.",
        )
        return redirect("regional:region", slug=self.region.slug)


class TeamConfirmView(View):
    """The institution's account (or a site admin) says the team is theirs."""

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
