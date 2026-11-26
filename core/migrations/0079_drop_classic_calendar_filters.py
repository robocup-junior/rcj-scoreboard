"""The classic calendar page is gone (#553): drop the view, league and stage it saved per user
(``UserPreference`` key ``calendar``). The calendar page keeps its state in the URL and never
read them. Rows holding anything else under that key stay."""

from django.db import migrations

CLASSIC_KEYS = {"view", "league", "stage"}


def drop_classic_filters(apps, schema_editor):
    UserPreference = apps.get_model("core", "UserPreference")
    stale = [
        row.pk
        for row in UserPreference.objects.filter(key="calendar")
        if isinstance(row.value, dict) and set(row.value) <= CLASSIC_KEYS
    ]
    UserPreference.objects.filter(pk__in=stale).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0078_people_roles")]

    operations = [migrations.RunPython(drop_classic_filters, migrations.RunPython.noop)]
