"""``handler403``: Django's stock view passes only the message, so the page can't pick its advice or way back."""

from django.shortcuts import render
from django.urls import reverse

from core.context_processors import scoped_slug
from core.mixins import NotGrantableDenied
from core.scopes import tournaments_visible_to


def permission_denied(request, exception):
    slug = scoped_slug(request)
    # An assigned referee may be denied inside a private tournament whose dashboard 404s for them.
    if slug is not None and tournaments_visible_to(request.user).filter(slug=slug).exists():
        back_url, back_label = reverse("tournament:dashboard", kwargs={"slug": slug}), "tournament"
    else:
        back_url, back_label = reverse("core:home"), "home page"
    context = {
        "exception": str(exception),
        "role_can_help": not isinstance(exception, NotGrantableDenied),
        "back_url": back_url,
        "back_label": back_label,
    }
    return render(request, "403.html", context, status=403)
