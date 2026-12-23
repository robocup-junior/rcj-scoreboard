"""``handler403``: Django's stock view passes only the message, so the page can't pick its advice or way back."""

from django.shortcuts import render
from django.urls import reverse

from core.mixins import NotGrantableDenied, RegionAdminDenied, SiteAdminDenied
from core.scopes import tournaments_visible_to
from core.web.context_processors import scoped_slug


def _grant_advice(exception) -> str:
    """Who can lift ``exception``: tournament roles, region admin rights or site admin only."""
    if isinstance(exception, NotGrantableDenied):
        return ""
    if isinstance(exception, SiteAdminDenied):
        return "To get access, ask a site admin."
    if isinstance(exception, RegionAdminDenied):
        return "To get access, ask a site admin to make your account a region admin."
    return (
        "To get access, ask an organizer of the tournament or your region admin to give "
        "your account the role it needs. Site admins can grant any role."
    )


def permission_denied(request, exception):
    slug = scoped_slug(request)
    # A tournament the caller can't see has no dashboard for them: send them home instead.
    visible = tournaments_visible_to(request.user, request)
    if slug is not None and visible.filter(slug=slug).exists():
        back_url, back_label = reverse("tournament:dashboard", kwargs={"slug": slug}), "tournament"
    else:
        back_url, back_label = reverse("core:home"), "home page"
    context = {
        "exception": str(exception),
        "grant_advice": _grant_advice(exception),
        "back_url": back_url,
        "back_label": back_label,
    }
    return render(request, "403.html", context, status=403)
