"""Container-orchestrator health probe (issue #37, spec §15.2).

Deliberately outside core/urls.py's tournament routing: /healthz/ must
stay unauthenticated, never redirect, and never depend on sessions or
middleware state beyond the database — Portainer/Docker healthchecks
treat any non-200 as unhealthy, including a 302 to the login page.

The spec mentions checking the "email queue" as well; there is no email
queue in this app (SMTP is called synchronously at send time), so the
probe checks the one stateful dependency: the database.
"""

import logging

from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def healthz(request):
    """200 with {"status": "ok"} when the DB answers; 503 otherwise."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        # Log the real cause for operators; the response body stays
        # generic so the probe never leaks connection details.
        logger.exception("healthz: database check failed")
        return JsonResponse({"status": "unhealthy", "database": "error"}, status=503)
    return JsonResponse({"status": "ok"})


class HealthCheckMiddleware:
    """Answer /healthz/ before ALLOWED_HOSTS validation can reject it.

    The Docker healthcheck probes http://127.0.0.1:8000/healthz/, but
    CommonMiddleware calls request.get_host() on every request and
    production ALLOWED_HOSTS deliberately excludes loopback (the
    settings tripwires refuse it). Verified empirically: without this,
    every in-container probe 400s with DisallowedHost and the
    orchestrator marks a healthy container unhealthy.

    Must be FIRST in MIDDLEWARE. Matching on request.path is safe —
    the path never touches the Host header — and the URLconf route
    stays registered so reverse("healthz") and same-host GETs work.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/healthz/":
            return healthz(request)
        return self.get_response(request)
