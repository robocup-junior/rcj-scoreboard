"""Container health probe: unauthenticated, never redirects, checks the DB only."""

import logging

from django.db import connection
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        # Log the cause for operators; keep the body generic.
        logger.exception("healthz: database check failed")
        return JsonResponse({"status": "unhealthy", "database": "error"}, status=503)
    return JsonResponse({"status": "ok"})


class HealthCheckMiddleware:
    """Answer /healthz/ before ALLOWED_HOSTS validation: the in-container probe
    sends a loopback Host that production settings deliberately reject.
    Must be first in MIDDLEWARE."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/healthz/":
            return healthz(request)
        return self.get_response(request)
