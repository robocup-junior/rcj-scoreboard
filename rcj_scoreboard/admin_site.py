"""Django admin as a break-glass tool: superusers only, mounted only when enabled.

``DJANGO_ADMIN_ENABLED`` (default: ``DEBUG``) decides whether ``rcj_scoreboard/urls.py``
mounts ``/admin/``. The app stays installed either way: auditlog registers its admin and
the tests exercise the admin classes. ``docs/deploy.md`` has the break-glass runbook.
"""

from django.conf import settings
from django.contrib.admin.apps import AdminConfig as DjangoAdminConfig
from django.contrib.admin.sites import AdminSite
from django.core import checks


class SuperuserAdminSite(AdminSite):
    """Only active superusers (site admins) get in: a leftover ``is_staff`` grants nothing.

    The app itself never reads ``is_staff``; a site admin is a superuser (``core.scopes``).
    """

    def has_permission(self, request):
        user = request.user
        return user.is_active and user.is_superuser


class AdminConfig(DjangoAdminConfig):
    """``django.contrib.admin`` with ``SuperuserAdminSite`` as ``admin.site``."""

    default_site = "rcj_scoreboard.admin_site.SuperuserAdminSite"

    def ready(self):
        super().ready()
        checks.register(check_admin_mounted_in_production, checks.Tags.security)


def check_admin_mounted_in_production(app_configs=None, **kwargs):
    """Warn on every start (``start-web.sh`` runs ``migrate``) while admin is left on."""
    if settings.DJANGO_ADMIN_ENABLED and not settings.DEBUG:
        return [
            checks.Warning(
                "Django admin is mounted at /admin/ with DEBUG off.",
                hint=(
                    "Admin edits bypass the archive lock and parts of the audit trail. "
                    "Unset DJANGO_ADMIN_ENABLED and restart once the fix is done "
                    "(docs/deploy.md, 'Django admin (last resort)')."
                ),
                id="rcj_scoreboard.W001",
            )
        ]
    return []
