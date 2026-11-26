from django.apps import AppConfig


class RescueConfig(AppConfig):
    name = "rescue"

    def ready(self):
        from inspection.sports import register
        from rescue import (
            calendar_feed,  # noqa: F401  (registers the runs provider)
            calendar_moves,  # noqa: F401  (registers the runs' calendar mover)
            inspection_gate,
        )

        register("rescue", inspection_gate.KIND)
        inspection_gate.KIND.connect_signals()
