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
    if not slug or match.namespace not in {"tournament", "soccer", "rescue", "materials"}:
        return ""
    from core import publish_bar as bars
    from core.models import Tournament
    from core.scopes import staff_snapshot

    tournament = Tournament.objects.filter(slug=slug).select_related("schedule_template").first()
    if tournament is None:
        return ""
    bar = bars.build(tournament, staff_snapshot(user, tournament))
    if not bar.visible:
        return ""
    return render_to_string("tournament/_publish_bar.html", {"bar": bar}, request=request)
