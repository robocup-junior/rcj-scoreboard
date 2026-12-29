"""Public container health probe and authenticated Prometheus metrics."""

import logging

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import redirect_to_login
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from django_prometheus.exports import ExportToDjangoView

logger = logging.getLogger(__name__)


def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("healthz: database check failed")
        return JsonResponse({"status": "unhealthy", "database": "error"}, status=503)
    return JsonResponse({"status": "ok"})


@never_cache
@require_safe
def metrics(request):
    """Allow a dedicated scraper token or the usual Django staff session."""
    header = request.headers.get("Authorization")  # not translated
    if header is not None:
        scheme, _, credential = header.partition(" ")
        token = settings.PROMETHEUS_METRICS_TOKEN
        if not token or scheme.lower() != "bearer" or not constant_time_compare(credential, token):
            challenge = {"WWW-Authenticate": "Bearer"}  # not translated
            return HttpResponse(status=401, headers=challenge)
    elif not admin.site.has_permission(request):
        return redirect_to_login(request.get_full_path(), "admin:login")
    return ExportToDjangoView(request)


class HealthCheckMiddleware:
    """Answers before ALLOWED_HOSTS validation, which rejects the probe's loopback Host."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/healthz/":
            return healthz(request)
        return self.get_response(request)
