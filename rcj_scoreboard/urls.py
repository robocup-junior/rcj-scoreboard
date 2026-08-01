"""Root URL configuration for rcj_scoreboard.

Five mount points are reserved at scaffolding time so downstream
issues don't churn root routing. See design spec §5b.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from core.health import healthz
from soccer.views import (
    RefereeAppLandingView,
    android_assetlinks,
    apple_app_site_association,
)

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
    path("t/<slug:slug>/", include("rescue.urls")),
    path("", include("core.urls")),
    # Deep-link plumbing for the referee app.
    # /r/<token>/ — fallback landing page when the app is not installed.
    # /.well-known/ — OS verification files for Android App Links and
    # Apple Universal Links.
    path("r/<str:token>/", RefereeAppLandingView.as_view(), name="referee_app_link"),
    path(".well-known/assetlinks.json", android_assetlinks, name="android_assetlinks"),
    path(
        ".well-known/apple-app-site-association",
        apple_app_site_association,
        name="apple_app_site_association",
    ),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
