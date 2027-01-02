"""Sign-in URLs, mounted at /accounts/."""

from django.urls import path

from core.views import auth

app_name = "accounts"

urlpatterns = [
    path("login/", auth.LoginView.as_view(), name="login"),
    path("login/sent/", auth.CodeView.as_view(), name="login_sent"),
    path("login/verify/", auth.verify_view, name="verify"),
    path("logout/", auth.logout_view, name="logout"),
]

# The same pages under the names django-allauth looks for. Its other pages (passwords, signing up,
# a list of e-mail addresses) are not mounted: an account has the one address it signs in with.
library_urlpatterns = [
    path("login/", auth.LoginView.as_view(), name="account_login"),
    path("login/", auth.LoginView.as_view(), name="account_request_login_code"),
    path("login/sent/", auth.CodeView.as_view(), name="account_confirm_login_code"),
]
