"""The 403 and 404 pages. Django's stock 403 view passes only the message, so its page can't pick
the advice or the way back; its 404 and CSRF views don't know the visitor's language."""

from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import csrf, defaults

from core.i18n import choice
from core.mixins import NotGrantableDenied, RegionAdminDenied, SiteAdminDenied
from core.scopes import tournaments_visible_to
from core.web.context_processors import scoped_slug


def _grant_advice(exception) -> str:
    """Who can lift ``exception``: tournament roles, region admin rights or site admin only."""
    if isinstance(exception, NotGrantableDenied):
        return ""
    if isinstance(exception, SiteAdminDenied):
        return _("To get access, ask a site admin.")
    if isinstance(exception, RegionAdminDenied):
        return _("To get access, ask a site admin to make your account a region admin.")
    return _(
        "To get access, ask an organizer of the tournament or your region admin to give "
        "your account the role it needs. Site admins can grant any role."
    )


def permission_denied(request, exception):
    _choose_language(request)
    slug = scoped_slug(request)
    # A tournament the caller can't see has no dashboard for them: send them home instead.
    visible = tournaments_visible_to(request.user, request)
    if slug is not None and visible.filter(slug=slug).exists():
        back_url, back_label = (
            reverse("tournament:dashboard", kwargs={"slug": slug}),
            _("Back to the tournament"),
        )
    else:
        back_url, back_label = reverse("core:home"), _("Back to the home page")
    context = {
        "exception": str(exception),
        "grant_advice": _grant_advice(exception),
        "back_url": back_url,
        "back_label": back_label,
    }
    return render(request, "403.html", context, status=403)


def _choose_language(request):
    """For a page outside ``pages.VIEWS``, or an address that leads nowhere: the middleware chose
    no language there, but these pages are translated."""
    if not hasattr(request, "translated_page"):
        choice.activate(request, follow_browser=True)


def not_found(request, exception):
    _choose_language(request)
    return defaults.page_not_found(request, exception)


def csrf_failure(request, reason=""):
    # Django checks the cookie before the middleware chooses a language.
    choice.activate(request, follow_browser=True)
    return csrf.csrf_failure(request, reason)
