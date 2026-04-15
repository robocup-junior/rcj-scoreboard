"""Root URL configuration for rcj_scoreboard.

Five mount points are reserved at scaffolding time so downstream
issues don't churn root routing. See design spec §5b.

Note on the swap form for the two empty includes:
`include("django_sesame.urls", namespace="accounts")` is only valid if
`django_sesame.urls` has no `app_name` (or one matching `"accounts"`).
If the third-party module defines its own `app_name`, use the
two-tuple form instead:

    include(("django_sesame.urls", "accounts"), namespace="accounts")

Same pattern applies to #31 when replacing the `api/v1/` placeholder.
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include(([], "api_v1"))),  # replaced in #31
    path("accounts/", include(([], "accounts"))),  # replaced in #8
    path("t/<slug:slug>/", include("public.urls")),
    path("", include("core.urls")),
]
