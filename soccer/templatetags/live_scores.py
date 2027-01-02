"""Live scores on a page: ``{% live_match pk %}`` where a match's score goes, and once
``{% live_feed tournament %}`` where the page says whether its scores are current.
``{% live_dropouts tournament %}`` keeps the to-dos of a dashboard current."""

import json
from urllib.parse import urlencode

from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html

from soccer.services import live_dropouts as dropouts
from soccer.services import live_socket

register = template.Library()


@register.simple_tag
def live_match(pk):
    """Empty and hidden until the match has a live score."""
    return format_html('<span class="live-match" data-live="{}" hidden></span>', pk)


@register.simple_tag
def live_feed(tournament, key=""):
    """``key``: the one in an overlay's link, which also has to open the scores."""
    if tournament.is_archived:
        return ""
    url = reverse("soccer:live_scores", args=[tournament.slug])
    return format_html(
        '<link rel="stylesheet" href="{}">'
        '<span class="live-feed" data-live-feed data-url="{}" data-pass="{}" hidden></span>'
        '<script src="{}" defer></script>',
        static("css/live_scores.css"),
        f"{url}?{urlencode({'key': key})}" if key else url,
        live_socket.pass_for(tournament),
        static("js/live_scores.js"),
    )


@register.simple_tag
def live_dropouts(tournament):
    """``data-known`` is what the page shows; the script asks whether it is still true."""
    return format_html(
        '<span data-live-dropouts="{}" data-known="{}" hidden></span><script src="{}" defer></script>',
        reverse("soccer:live_dropouts", args=[tournament.slug]),
        json.dumps(dropouts.keys(tournament)),
        static("js/todo_refresh.js"),
    )
