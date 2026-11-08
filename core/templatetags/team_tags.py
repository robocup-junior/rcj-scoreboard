"""Private portal controls only render for staff who may view a team as the team.

These tags run on GET pages, so they only read: every team has a portal, made with the team.
Permissions and the set of existing profiles are worked out once per request, not per row.
"""

from urllib.parse import urlencode

from django import template

from core.models import League
from core.roles import Cap
from core.scopes import can
from documents.models import TeamPortal
from documents.portal import can_view_as_team, portal_home_path

register = template.Library()


def _cached(request, key, compute):
    cache = request.__dict__.setdefault("_team_portal_cache", {})
    if key not in cache:
        cache[key] = compute()
    return cache[key]


def _tokens(request, tournament):
    """``{team_id: access_token}`` for every team of ``tournament`` that has a profile."""
    return _cached(
        request,
        ("tokens", tournament.pk),
        lambda: dict(
            TeamPortal.objects.filter(team__league__tournament=tournament).values_list(
                "team_id", "access_token"
            )
        ),
    )


@register.inclusion_tag("team/_portal_actions.html", takes_context=True)
def team_portal_actions(context, team, link_text=False, part=""):
    request = context["request"]
    league = team.league
    tournament = league.tournament
    if league.league_type not in (League.Type.RESCUE, League.Type.SOCCER):
        return {}
    if not _cached(
        request,
        ("services", league.pk),
        lambda: can_view_as_team(request.user, tournament, league),
    ):
        return {}
    token = _tokens(request, tournament).get(team.pk)
    if tournament.is_archived and token is None:
        # Archived: no portal to open, and nothing may be created.
        return {}
    private_portal_url = None
    if token is not None:
        private_portal_url = request.build_absolute_uri(portal_home_path(team, token))
    is_host = _cached(
        request,
        ("settings", tournament.pk),
        lambda: can(request.user, tournament, Cap.TOURNAMENT_SETTINGS),
    )
    return {
        "team": team,
        "tournament": tournament,
        "private_portal_url": private_portal_url,
        "account_portal_url": portal_home_path(team, "account")
        + "?"
        + urlencode({"back": request.get_full_path()}),
        "can_regenerate": is_host,
        "csrf_token": context.get("csrf_token"),
        "link_text": link_text,
        "part": part,
    }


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
