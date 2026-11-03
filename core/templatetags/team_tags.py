"""Private portal controls only render for authorized staff in Rescue leagues.

These tags run on GET pages, so they only read: a team without a portal profile gets a
"Create portal link" form (a host-only POST) instead of one minted while rendering.
Permissions and the set of existing profiles are worked out once per request, not per row.
"""

from django import template
from django.urls import reverse

from core.models import League
from core.roles import Cap
from core.scopes import can
from rescue.models import RescueTeamProfile
from rescue.portal import portal_home_path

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
            RescueTeamProfile.objects.filter(team__league__tournament=tournament).values_list(
                "team_id", "access_token"
            )
        ),
    )


@register.inclusion_tag("team/_portal_actions.html", takes_context=True)
def team_portal_actions(context, team):
    request = context["request"]
    league = team.league
    tournament = league.tournament
    rescue = league.league_type == League.Type.RESCUE
    if league.league_type not in (League.Type.RESCUE, League.Type.SOCCER):
        return {}
    cap = Cap.RESCUE_TEAM_SERVICES if rescue else Cap.DOCS_CONFIGURE
    if not _cached(
        request,
        ("services", league.pk),
        lambda: can(request.user, tournament, cap, league=league),
    ):
        return {}
    token = _tokens(request, tournament).get(team.pk)
    if tournament.is_archived and token is None:
        # Archived: no portal to open, and nothing may be created.
        return {}
    slug = tournament.slug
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
        "account_portal_url": portal_home_path(team, "account"),
        "create_url": reverse(
            "rescue:team_portal_create" if rescue else "materials:team_portal_create",
            kwargs={"slug": slug, "team_pk": team.pk},
        ),
        "can_regenerate": is_host,
        "can_create": not tournament.is_archived,
        "csrf_token": context.get("csrf_token"),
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
