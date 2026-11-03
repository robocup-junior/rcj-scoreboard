from django.apps import AppConfig


class RescueConfig(AppConfig):
    name = "rescue"

    def ready(self):
        from rescue import calendar  # noqa: F401  (registers the rescue calendar provider)
