import contextlib

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.audit import connect_set_null_logging

        connect_set_null_logging()
        from core import (
            contact_kinds,  # noqa: F401  (seeds a new tournament's contact kinds)
            event_categories,  # noqa: F401  (seeds a new tournament's categories)
            field_types,  # noqa: F401  (seeds a new tournament's field types)
            team_events_feed,  # noqa: F401  (registers the calendar items provider)
        )

        # Register notification hooks only when the I dependency is installed.
        with contextlib.suppress(ImportError):
            from core import team_events_notify  # noqa: F401
