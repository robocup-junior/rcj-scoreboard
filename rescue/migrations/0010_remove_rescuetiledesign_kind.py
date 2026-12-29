from django.db import migrations, models


def drop_the_kind_from_maps(apps, schema_editor):
    """A stored map keeps no kind either: the reader drops it, and a save that differs from the
    stored document makes the map a Draft again and clears its course check."""
    Map = apps.get_model("rescue", "RescueMap")
    for pk, definition in Map.objects.values_list("pk", "definition").iterator():
        designs = ((definition or {}).get("tile_set") or {}).get("designs") or {}
        if any("kind" in design for design in designs.values()):
            for design in designs.values():
                design.pop("kind", None)
            Map.objects.filter(pk=pk).update(definition=definition)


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
