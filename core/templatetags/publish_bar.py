from django import template
from django.template.loader import render_to_string

register = template.Library()


@register.simple_tag(takes_context=True)
def publish_bar(context):
    """The slim "N unpublished changes" bar under the page header, on every tournament page,
    for people who may publish (MAIL-D a). Nothing is rendered when nothing waits."""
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
    from core.models import Tournament
    from core.publish import bar as bars
    from core.roles import Cap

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
    # No request: the page around the bar has already run the context processors.
    return render_to_string("tournament/_publish_bar.html", {"bar": bar})


@register.simple_tag(takes_context=True)
def publish_reminder(context):
    """The "publish this change" dialog queued by a cancel (``soccer.publish.matches``)."""
    from django.template.loader import render_to_string

    request = context.get("request")
    if request is None:
        return ""
    from soccer.publish.matches import pop_publish_reminder

    reminders = pop_publish_reminder(request)
    if not reminders:
        return ""
    return render_to_string("_publish_reminder.html", {"reminders": reminders}, request=request)
