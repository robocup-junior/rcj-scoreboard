from django.apps import AppConfig
from django.db.models.signals import post_migrate


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from core.regions import sync_regions_after_migrate

        post_migrate.connect(sync_regions_after_migrate, sender=self)
