"""Verify the five reserved URL mount points resolve."""

import pytest
from django.test import Client
from django.urls import get_resolver


@pytest.mark.django_db
def test_admin_login_loads():
    # /admin/ is the only mount with a real view at this stage;
    # proves the root URLconf loads cleanly end-to-end.
    response = Client().get("/admin/login/")
    assert response.status_code == 200


def test_reserved_mounts_resolve_without_error():
    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    # Each entry below is the string form of the reserved prefix.
    for expected in ("admin/", "api/v1/soccer/", "accounts/", "t/<slug:slug>/", ""):
        assert expected in prefixes, f"mount {expected!r} not reserved; got {prefixes}"


def test_all_reserved_namespaces_registered():
    # Checks the namespace registry directly rather than inferring from
    # reverse() exceptions — NoReverseMatch is raised both for an
    # unknown namespace and for a missing name inside a known one, so
    # `reverse()` alone can't distinguish them.
    #
    # #10 vacated the `public` namespace (the /t/<slug>/ mount now goes
    # to core.tournament_urls with app_name="tournament"); #30 will
    # re-register `public` under a fresh mounting strategy for the
    # public read pages.
    namespaces = set(get_resolver().namespace_dict)
    for expected in ("soccer_api", "accounts", "core", "tournament"):
        assert expected in namespaces, f"namespace {expected!r} not registered; got {namespaces}"
