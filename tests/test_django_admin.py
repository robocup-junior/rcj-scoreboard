"""Django admin is a break-glass tool: unmounted by default in production, superusers only."""

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.urls import NoReverseMatch, reverse

from core.tests.factories import UserFactory
from rcj_scoreboard.admin_site import SuperuserAdminSite, check_admin_mounted_in_production

pytestmark = pytest.mark.django_db

ADMIN_PATHS = ("/admin/", "/admin/login/", "/admin/core/user/", "/admin/core/tournament/add/")


@pytest.mark.usefixtures("django_admin_off")
@pytest.mark.parametrize("path", ADMIN_PATHS)
def test_admin_is_a_404_with_the_flag_off(admin_client, path):
    assert admin_client.get(path).status_code == 404


@pytest.mark.usefixtures("django_admin_off")
def test_admin_urls_do_not_reverse_with_the_flag_off():
    with pytest.raises(NoReverseMatch):
        reverse("admin:index")


@pytest.mark.usefixtures("django_admin_on")
def test_a_superuser_gets_in_with_the_flag_on(admin_client):
    assert admin_client.get("/admin/").status_code == 200
    assert admin_client.get("/admin/core/user/").status_code == 200


def _assert_sent_to_admin_login(response):
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")


@pytest.mark.usefixtures("django_admin_on")
@pytest.mark.parametrize(
    "flags",
    [
        {"is_staff": True},  # a leftover staff flag grants nothing
        {"is_staff": True, "is_superuser": True, "is_active": False},  # deactivated site admin
        {},
    ],
    ids=["staff_only", "inactive_superuser", "plain"],
)
def test_only_active_superusers_get_in(client, flags):
    client.force_login(UserFactory(**flags))
    for path in ("/admin/", "/admin/core/user/", "/admin/core/tournament/add/"):
        _assert_sent_to_admin_login(client.get(path))
        _assert_sent_to_admin_login(client.post(path, {}))


@pytest.mark.usefixtures("django_admin_on")
def test_a_staff_only_user_cannot_sign_in_with_a_password(client):
    get_user_model().objects.create_user(
        email="staff@example.test", password="pw-for-the-test-only", is_staff=True
    )
    response = client.post(
        "/admin/login/?next=/admin/",
        {"username": "staff@example.test", "password": "pw-for-the-test-only"},
    )
    # The password is right and the account is staff, so the form signs it in...
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    # ...but the site still refuses it.
    _assert_sent_to_admin_login(client.get("/admin/"))


def test_admin_site_is_the_superuser_only_site():
    assert isinstance(admin.site, SuperuserAdminSite)


@pytest.mark.parametrize(
    "debug, enabled, warns",
    [(False, True, True), (False, False, False), (True, True, False), (True, False, False)],
)
def test_check_warns_when_admin_is_mounted_without_debug(settings, debug, enabled, warns):
    settings.DEBUG = debug
    settings.DJANGO_ADMIN_ENABLED = enabled
    ids = [message.id for message in check_admin_mounted_in_production()]
    assert ids == (["rcj_scoreboard.W001"] if warns else [])
