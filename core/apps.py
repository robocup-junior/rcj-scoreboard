import contextlib

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.activity.audit import connect_set_null_logging

        connect_set_null_logging()
        from core.fields import (
            types as field_types,  # noqa: F401  (seeds a new tournament's field types)
        )
        from core.team_events import (
            calendar_provider as team_events_calendar,  # noqa: F401  (registers the events provider)
        )
        from core.team_events import (
            categories as event_categories,  # noqa: F401  (seeds a new tournament's categories)
        )
        from core.teams import contact_kinds  # noqa: F401  (seeds a new tournament's contact kinds)

        # Register notification hooks only when the I dependency is installed.
        with contextlib.suppress(ImportError):
            from core.team_events import notify as team_events_notify  # noqa: F401
