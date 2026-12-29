from django.db import migrations, models
from django.utils import timezone


def drop_the_kind_from_maps(apps, schema_editor):
    """A stored map keeps no kind either: the reader drops it, and a save that differs from the
    stored document makes the map a Draft again and clears its course check."""
    Map = apps.get_model("rescue", "RescueMap")
    for pk, definition in Map.objects.values_list("pk", "definition").iterator():
        try:
            designs = definition["tile_set"]["designs"].values()
            found = [design.pop("kind") for design in designs if "kind" in design]
        except KeyError, TypeError, AttributeError:
            continue  # no tile set, or a definition the reader refuses too: leave it
        if found:
            Map.objects.filter(pk=pk).update(definition=definition, updated_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0009_judge_screens"),
    ]

    operations = [
        # The default is for going back: the column returns to rows that exist.
        migrations.AlterField(
            model_name="rescuetiledesign",
            name="kind",
            field=models.CharField(
                choices=[("drawing", "Drawing")], default="drawing", max_length=10
            ),
        ),
        migrations.RemoveField(model_name="rescuetiledesign", name="kind"),
        migrations.RunPython(drop_the_kind_from_maps, migrations.RunPython.noop),
    ]
