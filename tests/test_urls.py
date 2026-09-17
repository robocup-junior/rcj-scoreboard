import pytest
from django.urls import get_resolver


@pytest.mark.django_db
def test_admin_login_loads(client):
    assert client.get("/admin/login/").status_code == 200


def test_root_mounts_and_namespaces_registered():
    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    assert {"admin/", "api/v1/soccer/", "accounts/", "t/<slug:slug>/", ""} <= prefixes
    assert {"soccer_api", "accounts", "core", "tournament"} <= set(resolver.namespace_dict)
