from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.decorators.http import require_safe
from django_prometheus.exports import ExportToDjangoView

from core.health import healthz
from documents import urls as documents_urls
from inspection import urls as inspection_urls
from interviews import urls as interviews_urls
from rescue.rules import urls as rescue_rules_urls
from soccer.views.referee_app import (
    RefereeAppLandingView,
    android_assetlinks,
    apple_app_site_association,
)

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("metrics/", admin.site.admin_view(require_safe(ExportToDjangoView)), name="metrics"),
    path("admin/", admin.site.urls),
    path("api/v1/soccer/", include("soccer.urls_api")),
    path("accounts/", include("core.auth_urls")),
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

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
