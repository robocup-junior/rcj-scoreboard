"""Root URL configuration for rcj_scoreboard.

Five mount points are reserved at scaffolding time so downstream
issues don't churn root routing. See design spec §5b.
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include(([], "api_v1"))),
    path("accounts/", include(([], "accounts"))),
    path("t/<slug:slug>/", include("public.urls")),
    path("", include("core.urls")),
]
