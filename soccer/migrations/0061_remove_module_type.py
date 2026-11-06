from django.db import migrations, models


class Migration(migrations.Migration):
    """INS-7: a module is a MAC attached to a robot or team; there are no module types."""

    dependencies = [
        ("soccer", "0060_merge_match_number"),
    ]

    operations = [
        migrations.RemoveField(model_name="module", name="module_type"),
        migrations.AlterField(
            model_name="module",
            name="label",
            field=models.CharField(blank=True, max_length=100, verbose_name="Label / robot number"),
        ),
    ]
