import contextlib

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.audit import connect_set_null_logging
        from core.calendar import BlockProvider, register

        connect_set_null_logging()
        register(BlockProvider())
        from core import team_events_calendar  # noqa: F401  (registers the team events provider)

        # Registers the team events notification provider; #184 may not be part of this build.
        with contextlib.suppress(ImportError):
            from core import team_events_notify  # noqa: F401
