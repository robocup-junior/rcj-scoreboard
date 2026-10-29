import contextlib

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.audit import connect_set_null_logging

        connect_set_null_logging()
        # Registers the team events notification provider; #184 may not be part of this build.
        with contextlib.suppress(ImportError):
            from core import team_events_notify  # noqa: F401
