import contextlib

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.activity.audit import connect_set_null_logging

        connect_set_null_logging()
        # Imported for what they do on import, not for a name.
        import core.app_api.devices  # signs the app out with its session or account
        import core.badges.kinds  # seeds a new tournament's badge kinds
        import core.fields.types  # seeds a new tournament's field types
        import core.team_events.categories  # seeds a new tournament's categories
        import core.team_events.feed  # registers the calendar items provider
        import core.teams.contact_kinds  # seeds a new tournament's contact kinds

        # Register notification hooks only when the I dependency is installed.
        with contextlib.suppress(ImportError):
            import core.team_events.notify  # noqa: F401
