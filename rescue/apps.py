from django.apps import AppConfig


class RescueConfig(AppConfig):
    name = "rescue"

    def ready(self):
        from inspection.sports import register
        from rescue import (
            calendar,  # noqa: F401  (registers the rescue calendar provider)
            inspection_gate,
        )

        register("rescue", inspection_gate.RescueHooks())
        inspection_gate.connect_signals()
