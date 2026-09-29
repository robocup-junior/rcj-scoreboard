import pytest
from django.apps import apps
from django.urls import get_resolver, reverse

from core.apps import CoreConfig
from soccer.apps import SoccerConfig


@pytest.mark.django_db
def test_admin_login_loads(client):
    assert client.get("/admin/login/").status_code == 200


def test_root_mounts_and_namespaces_registered():
    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    assert {"admin/", "api/v1/soccer/", "accounts/", "t/<slug:slug>/", ""} <= prefixes
    assert {"soccer_api", "accounts", "core", "tournament", "rescue"} <= set(
        resolver.namespace_dict
    )


def test_rescue_namespace_reverses_tournament_scoped_landing():
    assert reverse("rescue:landing", kwargs={"slug": "demo"}) == "/t/demo/rescue/"


def test_apps_use_their_own_appconfig_classes():
    assert isinstance(apps.get_app_config("core"), CoreConfig)
    assert isinstance(apps.get_app_config("soccer"), SoccerConfig)
