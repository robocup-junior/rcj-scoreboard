"""Activity values that name an artwork file (#748) as download links."""

from django import template
from django.urls import reverse
from django.utils.html import format_html

from core.artwork_files import owned

register = template.Library()


@register.filter
def artwork_link(value, tournament):
    """``value`` as a link to ``tournament:artwork_file`` when it names one of the tournament's
    artwork files, else unchanged. ``tournament`` is None for a reader who may not download them
    (``Cap.TOURNAMENT_SETTINGS``), who sees the name only."""
    if tournament is None or not owned(value, tournament.pk):
        return value
    url = reverse("tournament:artwork_file", kwargs={"slug": tournament.slug, "file": value})
    return format_html('<a href="{}" download>{}</a>', url, value)
