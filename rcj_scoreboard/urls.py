from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.templatetags.static import static as static_url
from django.urls import include, path
from django.utils.functional import lazy
from django.views.generic import RedirectView

from core import auth_urls
from core.health import healthz, metrics
from documents import urls as documents_urls
from inspection import urls as inspection_urls
from interviews import urls as interviews_urls
from rescue.elements import urls as rescue_elements_urls
from rescue.maps.tile_library import urls as rescue_tiles_urls
from rescue.public import urls as rescue_public_urls
from rescue.rules import urls as rescue_rules_urls
from soccer.views.referee_app import (
    RefereeAppLandingView,
    android_assetlinks,
    apple_app_site_association,
)

urlpatterns = [
    # Browsers ask for /favicon.ico when a response has no icon link (PDFs, images).
    path(
        "favicon.ico",
        RedirectView.as_view(url=lazy(static_url, str)("favicon.ico")),
        name="favicon",
    ),
    path("healthz/", healthz, name="healthz"),
    path("metrics/", metrics, name="metrics"),
    path("admin/", admin.site.urls),
    path("api/v1/soccer/", include("soccer.urls_api")),
    path("api/v1/app/", include("core.app_api.urls")),
    path("api/v1/live/", include("soccer.urls_live_api")),
    path("accounts/", include("core.auth_urls")),
    path("accounts/", include(auth_urls.library_urlpatterns)),
    path("t/<slug:slug>/", include("core.tournament_urls")),
    path("t/<slug:slug>/", include("soccer.urls")),
    path("t/<slug:slug>/", include("rescue.urls")),
    path("t/<slug:slug>/", include("core.onstage_urls")),
    *(
        path("", include((patterns, namespace)))
        for namespace, patterns in (
            *documents_urls.NAMESPACES.items(),
            *inspection_urls.NAMESPACES.items(),
            *interviews_urls.NAMESPACES.items(),
            *rescue_rules_urls.NAMESPACES.items(),
            *rescue_tiles_urls.NAMESPACES.items(),
            *rescue_elements_urls.NAMESPACES.items(),
            *rescue_public_urls.NAMESPACES.items(),
        )
    ),
    path("", include("core.urls")),
    path("r/<str:token>/", RefereeAppLandingView.as_view(), name="referee_app_link"),
    path(".well-known/assetlinks.json", android_assetlinks, name="android_assetlinks"),
    path(
        ".well-known/apple-app-site-association",
        apple_app_site_association,
        name="apple_app_site_association",
    ),
]

handler403 = "core.views.errors.permission_denied"
handler404 = "core.views.errors.not_found"

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
