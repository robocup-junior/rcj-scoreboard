"""Root URL configuration for rcj_scoreboard.

Five mount points are reserved at scaffolding time so downstream
issues don't churn root routing. See design spec §5b.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from core.health import healthz

urlpatterns = [
    # Container-orchestrator probe (issue #37): unauthenticated, no
    # redirects, DB-reachability only. Mounted at the root so the
    # Docker/Portainer healthcheck URL never depends on app routing.
    path("healthz/", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    # `/api/v1/` — versioned JSON API root. Root owns the namespace; each
    # app mounts its own subtree below it (e.g. soccer at /api/v1/soccer/).
    path("api/v1/soccer/", include("soccer.urls_api")),
    path("accounts/", include("core.auth_urls")),
    path("t/<slug:slug>/", include("core.tournament_urls")),
    path("t/<slug:slug>/", include("soccer.urls")),
    path("", include("core.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
