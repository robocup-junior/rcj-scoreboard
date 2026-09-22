"""Root URL configuration."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from core.health import healthz
from soccer.views.referee_app import (
    RefereeAppLandingView,
    android_assetlinks,
    apple_app_site_association,
)

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("api/v1/soccer/", include("soccer.urls_api")),
    path("accounts/", include("core.auth_urls")),
    path("t/<slug:slug>/", include("core.tournament_urls")),
    path("t/<slug:slug>/", include("soccer.urls")),
    path("", include("core.urls")),
    # Referee-app deep links: fallback landing page + OS verification files.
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
