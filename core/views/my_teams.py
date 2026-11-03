"""The contact's own teams, independently of staff tournament membership."""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import render
from django.views import View

from core.notifications.optin import own_toggle
from core.team_contacts import linked_teams
from core.team_schedule import team_schedule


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
                        "schedule": team_schedule(team, include_results=True),
                        "notify": own_toggle(request.user, team.league.tournament),
                    }
                    for team in teams
                ],
            },
        )
