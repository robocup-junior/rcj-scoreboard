from django.apps import AppConfig


class SoccerConfig(AppConfig):
    name = "soccer"

    def ready(self):
        from inspection.sports import register
        from soccer import inspection_gate
        from soccer.calendar import (
            feed,  # noqa: F401  (registers the matches provider)
            mover,  # noqa: F401  (registers the matches' calendar mover)
        )
        from soccer.referees import conflict_alerts

        conflict_alerts.register()
        register("soccer", inspection_gate.KIND)
        inspection_gate.KIND.connect_signals()

        from core.setup import tournament_export
        from soccer.results import tournament_export as export_provider

        tournament_export.register("soccer", export_provider)
