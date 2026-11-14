from django.apps import AppConfig


class SoccerConfig(AppConfig):
    name = "soccer"

    def ready(self):
        from inspection.sports import register
        from soccer import (
            activity_context,  # noqa: F401  (registers the cascade-removal markers)
            calendar,  # noqa: F401  (registers the soccer calendar provider)
            conflict_alerts,
            inspection_gate,
        )

        conflict_alerts.register()
        register("soccer", inspection_gate.SoccerHooks())
