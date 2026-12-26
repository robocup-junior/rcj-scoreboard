import contextlib

from django.apps import AppConfig
from django.conf import settings


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.activity.audit import connect_set_null_logging

        connect_set_null_logging()
        # Imported for what they do on import, not for a name.
        import core.badges.kinds  # seeds a new tournament's badge kinds
        import core.fields.types  # seeds a new tournament's field types
        import core.team_events.categories  # seeds a new tournament's categories
        import core.team_events.feed  # registers the calendar items provider
        import core.teams.contact_kinds  # seeds a new tournament's contact kinds

        if settings.DEBUG:
            # The Docker build compiles the translations; a laptop does it when they changed.
            from core.i18n.catalogs import compile_all

            compile_all(only_stale=True)

        # Register notification hooks only when the I dependency is installed.
        with contextlib.suppress(ImportError):
            import core.team_events.notify  # noqa: F401
