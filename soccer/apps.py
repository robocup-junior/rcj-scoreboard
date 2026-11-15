from django.apps import AppConfig


class SoccerConfig(AppConfig):
    name = "soccer"

    def ready(self):
        from inspection.sports import register
        from soccer import (
            calendar,  # noqa: F401  (registers the soccer calendar provider)
            conflict_alerts,
            inspection_gate,
        )

        conflict_alerts.register()
        register("soccer", inspection_gate.KIND)
        inspection_gate.KIND.connect_signals()
