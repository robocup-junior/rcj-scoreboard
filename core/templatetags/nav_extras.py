from django import template
from django.template.defaultfilters import urlencode
from django.urls import reverse

register = template.Library()


@register.simple_tag(takes_context=True)
def url_with_next(context, viewname, **kwargs):
    """``reverse()`` plus ``?next=`` from the context's already-validated ``next_url``."""
    url = reverse(viewname, kwargs=kwargs)
    next_url = context.get("next_url")
    return f"{url}?next={urlencode(next_url)}" if next_url else url


@register.simple_tag(takes_context=True)
def url_back_here(context, viewname, **kwargs):
    """``reverse()`` plus ``?next=`` pointing at the current page, to start a round-trip.

    The target must still gate ``next`` through ``core.web.nav.safe_next_url``.
    """
    url = reverse(viewname, kwargs=kwargs)
    return f"{url}?next={urlencode(context['request'].get_full_path())}"


class _TournamentTimezoneNode(template.Node):
    def __init__(self, nodelist):
        self.nodelist = nodelist

    def render(self, context):
        import zoneinfo

        from django.utils import timezone as dj_timezone

        tournament = context.get("tournament")
        name = getattr(tournament, "timezone", None)
        try:
            tz = zoneinfo.ZoneInfo(name) if name else None
        except zoneinfo.ZoneInfoNotFoundError, ValueError, OSError:
            tz = None  # a bad zone name never breaks a page: fall back to the default zone
        if tz is None:
            return self.nodelist.render(context)
        with dj_timezone.override(tz):
            return self.nodelist.render(context)


@register.tag("tournament_timezone")
def tournament_timezone(parser, token):
    """``{% tournament_timezone %}...{% end_tournament_timezone %}``: show every time in the
    tournament's own zone (CON-17/18), never UTC. Unlike ``{% timezone %}`` a missing or unknown
    zone falls back to the default instead of raising."""
    nodelist = parser.parse(("end_tournament_timezone",))
    parser.delete_first_token()
    return _TournamentTimezoneNode(nodelist)


@register.inclusion_tag("tournament/_running_banner.html", takes_context=True)
def running_banner(context, tournament):
    """Names the other active tournaments (``live_tournaments``) the caller may see, so they
    notice working in the wrong one. Only for a caller who can change something here (any
    staff capability, the shell's ``nav_caps``); none for the public or read-only view, and
    none in an archived tournament: it is read-only."""
    from datetime import datetime

    from core.models import tournament_tz
    from core.web.landing import live_tournaments, tournament_status

    if tournament.is_archived or not context.get("nav_caps"):
        return {}
    others = [
        t
        for t in live_tournaments(context["request"].user, context["request"])
        if t.pk != tournament.pk
    ]
    today = datetime.now(tournament_tz(tournament)).date()
    here_live = tournament_status(tournament, today)[0] == "live"
    return {"tournament": tournament, "others": others, "here_live": here_live}
