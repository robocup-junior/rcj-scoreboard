"""Root URL configuration for rcj_scoreboard.

Five mount points are reserved at scaffolding time so downstream
issues don't churn root routing. See design spec §5b.
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    # `/api/v1/` — populated by #31. Replace with an `include()` of
    # the DRF URLconf; if that module declares its own `app_name`,
    # use `include(("soccer.urls_api", "api_v1"), namespace="api_v1")`.
    path("api/v1/", include(([], "api_v1"))),
    # `/accounts/` — populated by #8. django-sesame does not ship
    # a `sesame.urls` module; the integration pattern is to add
    # sesame's views directly, e.g.:
    #     path("login/", sesame.views.LoginView.as_view(), name="login")
    # inside a project-owned `accounts/urls.py` (new file in #8) that
    # declares `app_name = "accounts"`.
    path("accounts/", include(([], "accounts"))),
    path("t/<slug:slug>/", include("public.urls")),
    path("", include("core.urls")),
]
