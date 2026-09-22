"""INSTALLED_APPS points at the project's own AppConfig classes."""

from django.apps import apps

from core.apps import CoreConfig
from soccer.apps import SoccerConfig


def test_apps_are_wired_via_their_own_appconfig_classes():
    assert isinstance(apps.get_app_config("core"), CoreConfig)
    assert isinstance(apps.get_app_config("soccer"), SoccerConfig)
