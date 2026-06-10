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
