import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """INS-19 a: a module may name a team (optional), next to the free label / robot number."""

    dependencies = [
        ("core", "0037_stageround_paired_at"),
        ("soccer", "0061_remove_module_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="module",
            name="team",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="modules",
                to="core.team",
            ),
        ),
    ]
