"""Magic-link auth URLs, mounted at /accounts/."""

from django.urls import path

from core.views import auth

app_name = "accounts"

urlpatterns = [
    path("login/", auth.login_view, name="login"),
    path("login/sent/", auth.login_sent, name="login_sent"),
    path("login/verify/", auth.verify_view, name="verify"),
    path("logout/", auth.logout_view, name="logout"),
]
