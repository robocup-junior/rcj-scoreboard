"""Private portal controls only render for authorized staff.

A team's private portal link exists with the team (TM-01), so these tags only read: nothing is
created while rendering. Permissions and the set of existing profiles are worked out once per
request, not per row.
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


def _profiled(request, tournament):
    """Ids of the teams of ``tournament`` that already have a portal profile row."""
    return _cached(
        request,
        ("profiled", tournament.pk),
        lambda: set(
            RescueTeamProfile.objects.filter(team__league__tournament=tournament).values_list(
                "team_id", flat=True
            )
        ),
    )


def _services_cap(league):
    """The right that opens a team's portal tools: the sport's own, else the Cabinet's."""
    if league.league_type == League.Type.RESCUE:
        return Cap.RESCUE_TEAM_SERVICES
    if league.league_type == League.Type.SOCCER:
        return Cap.DOCS_CONFIGURE
    return Cap.TEAM_RESOURCES


@register.filter
def account_portal_path(team):
    """The portal of ``team`` as a signed-in member of the team opens it (any kind of league)."""
    return portal_home_path(team, "account")


@register.inclusion_tag("team/_portal_actions.html", takes_context=True)
def team_portal_actions(context, team):
    request = context["request"]
    league = team.league
    tournament = league.tournament
    cap = _services_cap(league)
    if not _cached(
        request,
        ("services", league.pk),
        lambda: can(request.user, tournament, cap, league=league),
    ):
        return {}
    if tournament.is_archived and team.pk not in _profiled(request, tournament):
        # Archived: a team that never opened its portal has none to open, and nothing may be
        # created.
        return {}
    is_host = _cached(
        request,
        ("settings", tournament.pk),
        lambda: can(request.user, tournament, Cap.TOURNAMENT_SETTINGS),
    )
    return {
        "team": team,
        "tournament": tournament,
        "private_portal_url": request.build_absolute_uri(portal_home_path(team, team.portal_token)),
        "account_portal_url": portal_home_path(team, "account"),
        "can_regenerate": is_host and not tournament.is_archived,
        "regenerate_url": reverse(
            "rescue:team_portal_regenerate",
            kwargs={"slug": tournament.slug, "team_pk": team.pk},
        ),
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
