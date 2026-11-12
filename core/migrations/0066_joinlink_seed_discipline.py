from django.db import migrations, models


def backfill_default_labels(apps, schema_editor):
    JoinLink = apps.get_model("core", "JoinLink")
    for label, discipline in (
        ("Soccer volunteers", "soccer"),
        ("Rescue volunteers", "rescue"),
        ("OnStage volunteers", "onstage"),
    ):
        JoinLink.objects.filter(label=label).update(seed_discipline=discipline)


class Migration(migrations.Migration):
    dependencies = [("core", "0065_contactkind")]
    operations = [
        migrations.AddField(
            model_name="joinlink",
            name="seed_discipline",
            field=models.CharField(blank=True, default="", editable=False, max_length=16),
        ),
        migrations.RunPython(backfill_default_labels, migrations.RunPython.noop),
    ]
