"""Team page helpers: the portal of a team, View as team, how to reach it, and the note about its
unpublished matches."""

from django import template

from core.models import League
from core.roles import Cap
from core.teams.reach import reach_contacts
from core.web.nav import append_next
from documents.portal import can_view_as_team_cached, portal_url

register = template.Library()


@register.inclusion_tag("team/_portal_actions.html", takes_context=True)
def team_portal_actions(context, team):
    """The actions on a team row or page, for staff who may view the portal as the team:
    **View as team**, which opens it in a new tab with the current page as the way back.
    Permissions are worked out once per league and request, not per row."""
    request = context["request"]
    tournament = context.get("tournament")
    if tournament is None or tournament.pk != team.league.tournament_id:
        tournament = team.league.tournament
    if not can_view_as_team_cached(request, team, tournament):
        return {}
    return {"view_as_url": append_next(portal_url(team, tournament), request.get_full_path())}


@register.inclusion_tag("team/_publication_note.html", takes_context=True)
def team_publication_note(context, team):
    """For a host viewing a Soccer team: its matches that are still internal."""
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


@register.inclusion_tag("team/_reach.html", takes_context=True)
def team_reach(context, team):
    """The "Reach team" details for staff (#384): nothing unless the page's ``caps`` hold
    ``teams.reach.view``. List pages call ``core.teams.reach.attach_reach`` first so rows do not
    query one by one."""
    if team is None or Cap.TEAMS_REACH_VIEW not in (context.get("caps") or ()):
        return {"team": team, "contacts": []}
    return {"team": team, "contacts": reach_contacts(team)}
