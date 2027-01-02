"""Answers the setup wizard's background save with a verdict instead of a redirect (V5-7).

"Save and continue" posts the page's form with ``X-Requested-With: wizard``. A view that
refuses the save redirects with an error message, and so does a session timeout (to the
login page), so a followed redirect cannot tell "saved" from "refused". For such a request
a redirect becomes an empty 204: ``X-Wizard-Saved: 1`` when nothing went wrong,
with the current move and return URLs. Otherwise ``X-Wizard-Saved: 0`` includes
``X-Wizard-Location`` for the page to open to show the problem.
"""

from urllib.parse import urlsplit

from django.contrib.messages import constants
from django.http import HttpResponse
from django.urls import Resolver404, resolve, reverse

HEADER = "wizard"


class WizardSaveMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.method != "POST" or request.headers.get("X-Requested-With") != HEADER:
            return response
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location", "")  # not translated
        queued = getattr(getattr(request, "_messages", None), "_queued_messages", [])
        refused = any(m.level >= constants.ERROR for m in queued)
        if not refused and not _is_login(location):
            verdict = HttpResponse(status=204)
            verdict["X-Wizard-Saved"] = "1"
            verdict["X-Wizard-Location"] = location
            # The successful redirect knows the saved slug, even when Basics renamed it.
            try:
                match = resolve(urlsplit(location).path)
            except Resolver404:
                pass
            else:
                if slug := match.kwargs.get("slug"):
                    verdict["X-Wizard-Move"] = reverse(
                        "tournament:setup_move", kwargs={"slug": slug}
                    )
            return verdict
        verdict = HttpResponse(status=204)
        verdict["X-Wizard-Saved"] = "0"
        verdict["X-Wizard-Location"] = location
        return verdict


def _is_login(location: str) -> bool:
    from django.conf import settings
    from django.shortcuts import resolve_url

    login = resolve_url(settings.LOGIN_URL)
    return location.split("?", 1)[0].rstrip("/") == login.rstrip("/")
