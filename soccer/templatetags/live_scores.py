"""Live scores on a page: ``{% live_match pk %}`` where a match's score goes, and once
``{% live_feed tournament %}`` where the page says whether its scores are current."""

from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html

from soccer.services import live_socket
from soccer.services.live_push import live_pass

register = template.Library()


@register.simple_tag
def live_match(pk):
    """Empty and hidden until the match has a live score."""
    return format_html('<span class="live-match" data-live="{}" hidden></span>', pk)


@register.simple_tag
def live_feed(tournament):
    if tournament.is_archived:
        return ""
    return format_html(
        '<link rel="stylesheet" href="{}">'
        '<span class="live-feed" data-live-feed data-url="{}" data-pass="{}" hidden></span>'
        '<script src="{}" defer></script>',
        static("css/live_scores.css"),
        reverse("soccer:live_scores", args=[tournament.slug]),
        live_pass(tournament) if live_socket.served else "",
        static("js/live_scores.js"),
    )
