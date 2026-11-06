"""Scheduling has four values (P-C3'): "info" takes over ``info_only``, which goes."""

from django.db import migrations


def info_to_scheduling(apps, schema_editor):
    """An Info only item, or one of the Info category, becomes "info". Avoid stays Avoid (the
    scheduler read an info-only Avoid as a block); a Try to avoid that was info only never warned,
    so it becomes "info" too."""
    TeamEvent = apps.get_model("core", "TeamEvent")
    from django.db.models import Q

    TeamEvent.objects.filter(Q(info_only=True) | Q(kind="info")).exclude(scheduling="avoid").update(
        scheduling="info"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0050_eventcategory"),
    ]

    operations = [
        migrations.RunPython(info_to_scheduling, migrations.RunPython.noop),
        migrations.RemoveField(model_name="teamevent", name="info_only"),
    ]
