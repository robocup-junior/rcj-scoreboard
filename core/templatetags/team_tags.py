"""Team page helpers: the portal path of a team and the note about its unpublished matches."""

from django import template

from core.models import League
from documents.portal import portal_url

register = template.Library()


@register.filter
def account_portal_path(team):
    """The portal of ``team`` as a signed-in member of the team opens it (any kind of league)."""
    return portal_url(team)


@register.inclusion_tag("team/_publication_note.html", takes_context=True)
def team_publication_note(context, team):
    """For a host viewing a Soccer team: its matches that are still internal (U006)."""
    if team.league.league_type != League.Type.SOCCER:
        return {}
    from django.db.models import Q

    from soccer.models import Match

    internal = (
        Match.objects.internal()
        .filter(Q(home_team=team) | Q(away_team=team), is_bye=False)
        .exclude(status=Match.Status.CANCELLED)
        .count()
    )
    if not internal:
        return {}
    league = team.league
    return {
        "internal": internal,
        "tournament": league.tournament,
        "league": league,
    }
