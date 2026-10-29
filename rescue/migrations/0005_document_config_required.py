"""Step 3 of 3: make the config links required and move uniqueness onto them.

Reverse refuses while a config of another material kind exists (a OneToOne document per
profile could not hold it)."""

import django.db.models.deletion
from django.db import migrations, models


def refuse_if_soccer_materials(apps, schema_editor):
    """Reverse only: a OneToOne document per league cannot hold the other material kinds."""
    Config = apps.get_model("rescue", "RescueDocumentConfig")
    if Config.objects.exclude(kind="document").exists():
        raise RuntimeError(
            "Cannot reverse rescue.0003: configs of another material kind exist. "
            "Delete them first."
        )


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0004_backfill_document_configs"),
    ]

    operations = [
        migrations.AlterField(
            model_name="rescueteamdocument",
            name="config",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="team_documents",
                to="rescue.rescuedocumentconfig",
            ),
        ),
        migrations.AlterField(
            model_name="rescuereviewblock",
            name="config",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="review_blocks",
                to="rescue.rescuedocumentconfig",
            ),
        ),
        migrations.AlterField(
            model_name="rescueteamdocument",
            name="profile",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="documents",
                to="rescue.rescueteamprofile",
            ),
        ),
        migrations.AddConstraint(
            model_name="rescueteamdocument",
            constraint=models.UniqueConstraint(
                fields=("profile", "config"), name="rescueteamdocument_one_per_config"
            ),
        ),
        migrations.RemoveConstraint(
            model_name="rescuereviewblock", name="rescuereviewblock_one_per_key"
        ),
        migrations.AddConstraint(
            model_name="rescuereviewblock",
            constraint=models.UniqueConstraint(
                fields=("config", "client_key"), name="rescuereviewblock_one_per_key"
            ),
        ),
        # --- Rubric levels and bonus items ---
        migrations.AddField(
            model_name="rescuereviewquestion",
            name="levels",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="rescuereviewquestion",
            name="bonus",
            field=models.BooleanField(default=False),
        ),
        # Last, so it runs first on a reverse.
        migrations.RunPython(migrations.RunPython.noop, refuse_if_soccer_materials),
    ]
