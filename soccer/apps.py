from django.apps import AppConfig


class SoccerConfig(AppConfig):
    name = "soccer"

    def ready(self):
        from inspection.sports import register
        from soccer import inspection_gate
        from soccer.calendar import (
            provider as calendar,  # noqa: F401  (registers the soccer calendar provider)
        )
        from soccer.referees import conflict_alerts

        conflict_alerts.register()
        register("soccer", inspection_gate.KIND)
        inspection_gate.KIND.connect_signals()
