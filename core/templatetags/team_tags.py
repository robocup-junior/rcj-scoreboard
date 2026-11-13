"""Team page helpers: the portal of a team, View as team, and the note about its unpublished
matches."""

from django import template

from core.models import League
from core.nav import append_next
from documents.portal import can_view_as_team, portal_url

register = template.Library()


@register.filter
def team_portal_path(team):
    """The portal of ``team`` as a signed-in member of the team opens it (any kind of league)."""
    return portal_url(team)


@register.inclusion_tag("team/_portal_actions.html", takes_context=True)
def team_portal_actions(context, team):
    """The actions on a team row or page, for staff who may view the portal as the team:
    **View as team**, which opens it in a new tab with the current page as the way back.
    Permissions are worked out once per league and request, not per row."""
    request = context["request"]
    tournament = context.get("tournament")
    if tournament is None or tournament.pk != team.league.tournament_id:
        tournament = team.league.tournament
    cache = request.__dict__.setdefault("_view_as_team_cache", {})
    if team.league_id not in cache:
        cache[team.league_id] = can_view_as_team(request.user, team, tournament)
    if not cache[team.league_id]:
        return {}
    return {"view_as_url": append_next(portal_url(team, tournament), request.get_full_path())}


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
