import zoneinfo

from django import template
from django.template.defaultfilters import urlencode
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core.models import Tournament
from core.publish import bar as bars
from core.roles import Cap
from core.web.landing import live_tournaments, tournament_status
from soccer.publish.matches import pop_publish_reminder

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
        tournament = context.get("tournament")
        name = getattr(tournament, "timezone", None)
        try:
            tz = zoneinfo.ZoneInfo(name) if name else None
        except zoneinfo.ZoneInfoNotFoundError, ValueError, OSError:
            tz = None  # a bad zone name never breaks a page: fall back to the default zone
        if tz is None:
            return self.nodelist.render(context)
        with timezone.override(tz):
            return self.nodelist.render(context)


@register.tag("tournament_timezone")
def tournament_timezone(parser, token):
    """``{% tournament_timezone %}...{% end_tournament_timezone %}``: show every time in the
    tournament's own zone, never UTC. Unlike ``{% timezone %}`` a missing or unknown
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
    if tournament.is_archived or not context.get("nav_caps"):
        return {}
    others = [
        t
        for t in live_tournaments(context["request"].user, context["request"])
        if t.pk != tournament.pk
    ]
    here_live = tournament_status(tournament)[0] == "live"
    return {"tournament": tournament, "others": others, "here_live": here_live}


@register.simple_tag(takes_context=True)
def publish_bar(context):
    """The slim "N unpublished changes" bar under the page header, on every tournament page,
    for people who may publish. Nothing is rendered when nothing waits."""
    request = context.get("request")
    user = getattr(request, "user", None)
    match = getattr(request, "resolver_match", None)
    if user is None or not user.is_authenticated or match is None:
        return ""
    slug = context.get("current_tournament_slug")
    if not slug or match.namespace not in {
        "tournament",
        "soccer",
        "rescue",
        "documents",
        "cabinet",
    }:
        return ""
    # The shell already loaded the leagues and the caller's caps for each (nav_caps): no extra
    # lookups for people who may not publish.
    editable = [
        lg.pk
        for lg in context.get("nav_tournament_leagues", [])
        if Cap.SCHEDULE_EDIT in getattr(lg, "nav_caps", ())
    ]
    if not editable:
        return ""
    tournament = Tournament.objects.filter(slug=slug).select_related("schedule_template").first()
    if tournament is None:
        return ""
    caps = context.get("nav_caps", ())
    bar = bars.build(
        tournament,
        editable,
        events_ok=Cap.SCHEDULE_EDIT in caps,
        host=Cap.TOURNAMENT_SETTINGS in caps,
    )
    if not bar.visible:
        return ""
    return render_to_string("tournament/_publish_bar.html", {"bar": bar}, request=request)


@register.simple_tag(takes_context=True)
def publish_reminder(context):
    """The "publish this change" dialog queued by a cancel (``soccer.publish.matches``): rendered
    once, on the next full page, and gone after it."""
    request = context.get("request")
    if request is None:
        return ""
    reminders = pop_publish_reminder(request)
    if not reminders:
        return ""
    return render_to_string("_publish_reminder.html", {"reminders": reminders}, request=request)
