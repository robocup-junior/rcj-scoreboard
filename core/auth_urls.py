"""URLs for the magic-link auth flow (§10.1). Mounted at /accounts/."""

from django.urls import path

from core import auth_views

app_name = "accounts"

urlpatterns = [
    path("login/", auth_views.login_view, name="login"),
    path("login/sent/", auth_views.login_sent, name="login_sent"),
    path("login/verify/", auth_views.verify_view, name="verify"),
    path("logout/", auth_views.logout_view, name="logout"),
]
