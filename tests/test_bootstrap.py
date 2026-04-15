"""Bootstrap test: proves Django starts with all three apps installed."""

from django.apps import apps


def test_apps_registry_ready():
    assert apps.ready, "Django app registry should be populated"
    assert apps.is_installed("core"), "core app must be in INSTALLED_APPS"
    assert apps.is_installed("soccer"), "soccer app must be in INSTALLED_APPS"
    assert apps.is_installed("public"), "public app must be in INSTALLED_APPS"
