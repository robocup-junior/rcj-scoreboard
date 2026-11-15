from django.db import migrations, models

BY_NAME = {
    "Rescue Line": "rescue_line",
    "Rescue Maze": "rescue_maze",
    "Rescue Simulation": "rescue_simulation",
}

CHOICES = [
    ("vision", "Soccer Vision"),
    ("infrared", "Soccer Infrared"),
    ("entry_sk", "Soccer Entry Standard Kit"),
    ("entry_ir", "Soccer Entry Infrared"),
    ("rescue_line", "Rescue Line"),
    ("rescue_maze", "Rescue Maze"),
    ("rescue_simulation", "Rescue Simulation"),
    ("onstage", "OnStage"),
]


def split_rescue_key(apps, schema_editor):
    """The three bundled Rescue rows each get their own key; a copy follows its source, any
    other row of the old shared key becomes Rescue Line."""
    Template = apps.get_model("inspection", "ChecklistTemplate")
    for template in Template.objects.filter(template_key="rescue", source__isnull=True):
        template.template_key = BY_NAME.get(template.name, "rescue_line")
        template.save(update_fields=["template_key"])
    for template in Template.objects.filter(template_key="rescue").select_related("source"):
        template.template_key = (
            template.source.template_key if template.source else "rescue_line"
        )
        template.save(update_fields=["template_key"])


class Migration(migrations.Migration):
    dependencies = [("inspection", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="checklisttemplate",
            name="template_key",
            field=models.CharField(blank=True, choices=CHOICES, max_length=32),
        ),
        migrations.RunPython(split_rescue_key, migrations.RunPython.noop),
    ]
