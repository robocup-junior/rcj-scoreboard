from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.audit import connect_set_null_logging

        connect_set_null_logging()
