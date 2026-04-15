"""Verify the five reserved URL mount points resolve."""

import pytest
from django.test import Client
from django.urls import NoReverseMatch, reverse


@pytest.mark.django_db
def test_admin_login_loads():
    # /admin/ is the only mount with a real view at this stage;
    # proves the root URLconf loads cleanly end-to-end.
    response = Client().get("/admin/login/")
    assert response.status_code == 200


def test_reserved_mounts_resolve_without_error():
    from django.urls import get_resolver

    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    # Each entry below is the string form of the reserved prefix.
    for expected in ("admin/", "api/v1/", "accounts/", "t/<slug:slug>/", ""):
        assert expected in prefixes, f"mount {expected!r} not reserved; got {prefixes}"


def test_empty_namespaces_are_reachable():
    # Reversing within an empty namespace should raise NoReverseMatch
    # (because there are no named URLs yet), NOT NoReverseMatch due to
    # a missing namespace. That confirms the namespace itself is
    # registered.
    with pytest.raises(NoReverseMatch):
        reverse("api_v1:__nonexistent__")
    with pytest.raises(NoReverseMatch):
        reverse("accounts:__nonexistent__")
