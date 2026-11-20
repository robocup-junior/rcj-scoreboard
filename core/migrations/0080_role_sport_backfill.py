"""A league role takes its league's sport (``Role.sport`` was added empty by ``0079``)."""

from django.db import migrations
from django.db.models import OuterRef, Subquery


def fill_sport(apps, schema_editor):
    Role = apps.get_model("core", "Role")
    League = apps.get_model("core", "League")
    Role.objects.filter(league__isnull=False).update(
        sport=Subquery(League.objects.filter(pk=OuterRef("league_id")).values("league_type")[:1])
    )


class Migration(migrations.Migration):
    dependencies = [("core", "0079_roles")]

    operations = [migrations.RunPython(fill_sport, migrations.RunPython.noop)]
