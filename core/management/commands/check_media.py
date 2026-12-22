"""List the file names in the database that have no file in storage (#748)."""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import models


class Command(BaseCommand):
    help = (
        "List each stored file name (artwork, photos, documents, ...) whose file is missing, "
        "such as after restoring a dump without its media snapshot. Fails when one is."
    )

    def handle(self, *args, **options):
        missing = 0
        for model in apps.get_models():
            if model._meta.proxy:
                continue
            for field in model._meta.concrete_fields:
                if not isinstance(field, models.FileField):
                    continue
                rows = model._base_manager.filter(**{f"{field.attname}__gt": ""})
                for pk, name in rows.values_list("pk", field.attname).iterator():
                    if not field.storage.exists(name):
                        missing += 1
                        self.stdout.write(f"{model._meta.label}.{field.name} {pk}: {name}")
        if missing:
            raise CommandError(f"{missing} file(s) missing.")
        if options["verbosity"] >= 2:
            self.stdout.write("Every file is there.")
