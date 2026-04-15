"""Bootstrap test: proves Django starts with all three apps installed."""

from django.apps import apps

from core.apps import CoreConfig
from public.apps import PublicConfig
from soccer.apps import SoccerConfig


def test_apps_are_wired_via_their_own_appconfig_classes():
    # `apps.ready` is a tautology inside pytest-django (Django has
    # already called setup() by the time this test runs), so check
    # the actual wiring: each app-label resolves to an instance of
    # the project's own AppConfig subclass, proving INSTALLED_APPS
    # points at `core.apps.CoreConfig` (not just `"core"`) etc.
    assert isinstance(apps.get_app_config("core"), CoreConfig)
    assert isinstance(apps.get_app_config("soccer"), SoccerConfig)
    assert isinstance(apps.get_app_config("public"), PublicConfig)
