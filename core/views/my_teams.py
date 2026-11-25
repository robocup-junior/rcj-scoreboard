"""The contact's own teams, independently of staff tournament membership."""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.urls import reverse
from django.views import View

from core.ical.views import is_host, team_calendar
from core.notifications.optin import own_toggle
from core.teams.contacts import linked_teams
from core.teams.schedule import team_schedule
from documents.portal import portal_url


class MyTeamsView(LoginRequiredMixin, View):
    def get(self, request):
        teams = linked_teams(request.user).order_by(
            "league__tournament__start_date", "league__order", "name"
        )
        return render(
            request,
            "team/my_teams.html",
            {
                "team_cards": [
                    {
                        "team": team,
                        "tournament": team.league.tournament,
                        "portal_url": portal_url(team, team.league.tournament),
                        "schedule": team_schedule(team, include_results=True),
                        "notify": own_toggle(request.user, team.league.tournament),
                        "calendar": team_calendar(request, team),
                        "calendar_action_url": reverse("core:my_team_calendar", args=[team.pk]),
                        "calendar_is_host": is_host(request.user, team.league.tournament),
                    }
                    for team in teams
                ],
            },
        )
