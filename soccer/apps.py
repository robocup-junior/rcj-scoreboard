from django.apps import AppConfig


class SoccerConfig(AppConfig):
    name = "soccer"

    def ready(self):
        from soccer import (
            calendar,  # noqa: F401  (registers the soccer calendar provider)
            conflict_alerts,
        )

        conflict_alerts.register()
