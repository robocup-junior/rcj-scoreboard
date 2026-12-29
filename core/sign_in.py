"""A signed-out caller on a page that needs an account gets the sign-in page (#570).

Views raise ``SignInRequired``; ``SignInRequiredMiddleware`` answers it with the sign-in
redirect (``next=`` the page), or a JSON 401 for fetch callers, which cannot use that page.
"""

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, JsonResponse
from django.shortcuts import resolve_url
from django.utils.translation import gettext as _


class SignInRequired(Http404):
    """Sign in first. A 404 subclass, so where the middleware does not run it stays a 404."""


def wants_json(request) -> bool:
    """A fetch caller that reads JSON, not a page."""
    return request.content_type == "application/json" or "application/json" in (
        request.headers.get("Accept", "")  # not translated
    )


class SignInRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if not isinstance(exception, SignInRequired):
            return None
        if wants_json(request):
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "signed_out",
                    "error": _("You are signed out. Sign in again; nothing was changed."),
                    "login_url": resolve_url(settings.LOGIN_URL),
                },
                status=401,
            )
        return redirect_to_login(request.get_full_path())
