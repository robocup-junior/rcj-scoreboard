"""An event can hold several tables (P-C18): ``field`` (one table) becomes ``fields``."""

from django.db import migrations, models


def copy_field_to_fields(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.filter(field__isnull=False).iterator():
        event.fields.add(event.field_id)


def copy_fields_to_field(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.all().iterator():
        first = event.fields.order_by("pk").first()
        if first is not None:
            event.field_id = first.pk
            event.save(update_fields=["field"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0051_teamevent_scheduling_info"),
    ]

    operations = [
        migrations.AddField(
            model_name="teamevent",
            name="fields",
            field=models.ManyToManyField(
                blank=True,
                help_text="Tables the event holds: each is busy for the event's time. Events rarely span tables.",
                related_name="team_events_tmp",
                to="core.field",
            ),
        ),
        migrations.RunPython(copy_field_to_fields, copy_fields_to_field),
        migrations.RemoveField(model_name="teamevent", name="field"),
        migrations.AlterField(
            model_name="teamevent",
            name="fields",
            field=models.ManyToManyField(
                blank=True,
                help_text="Tables the event holds: each is busy for the event's time. Events rarely span tables.",
                related_name="team_events",
                to="core.field",
            ),
        ),
    ]
