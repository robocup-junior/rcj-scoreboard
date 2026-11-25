import contextlib

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.activity.audit import connect_set_null_logging

        connect_set_null_logging()
        # Imported for what they do on import, not for a name.
        import core.fields.types  # seeds a new tournament's field types
        import core.team_events.calendar_provider  # registers the events provider
        import core.team_events.categories  # seeds a new tournament's categories
        import core.teams.contact_kinds  # seeds a new tournament's contact kinds

        # Register notification hooks only when the I dependency is installed.
        with contextlib.suppress(ImportError):
            import core.team_events.notify  # noqa: F401
