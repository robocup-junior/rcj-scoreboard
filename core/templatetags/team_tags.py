"""Private portal controls only render for authorized staff in Rescue leagues."""

from django import template
from django.urls import reverse

from core.models import League
from core.roles import Cap
from core.scopes import can
from rescue.models import RescueTeamProfile
from rescue.portal import team_portal_url

register = template.Library()


@register.inclusion_tag("team/_portal_actions.html", takes_context=True)
def team_portal_actions(context, team):
    request = context["request"]
    tournament = team.league.tournament
    if team.league.league_type != League.Type.RESCUE or not can(
        request.user, tournament, Cap.RESCUE_TEAM_SERVICES, league=team.league
    ):
        return {}
    if tournament.is_archived and not RescueTeamProfile.objects.filter(team=team).exists():
        # Archived: no portal to open, and minting one on this GET would write.
        return {}
    return {
        "team": team,
        "tournament": tournament,
        "private_portal_url": team_portal_url(request, team),
        "account_portal_url": reverse(
            "rescue:team_portal_home",
            kwargs={
                "slug": tournament.slug,
                "team_pk": team.pk,
                "token": "account",
            },
        ),
        "can_regenerate": can(request.user, tournament, Cap.TOURNAMENT_SETTINGS),
    }
