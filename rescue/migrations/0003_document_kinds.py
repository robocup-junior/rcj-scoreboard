"""Generalise the Rescue document models to one config per (league, material kind) (#402).

Step 1 of 3 (schema, nullable links). The new config columns default to Rescue's own
behaviour (closed at the deadline, normalized scoring, not counted toward a ranking). Split
from the data step and the tightening step so PostgreSQL never alters a table with pending
trigger events from the backfill.
"""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0023_shortlink"),
        ("rescue", "0002_rescuedocumentreviewer_via_grant"),
    ]

    operations = [
        # --- RescueDocumentConfig: material kind and per-material settings ---
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="kind",
            field=models.CharField(
                choices=[
                    ("document", "Document (Rescue)"),
                    ("tdp", "Team description paper"),
                    ("poster", "Poster"),
                    ("video", "Video"),
                    ("journal", "Engineering journal"),
                ],
                default="document",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="requirement",
            field=models.CharField(
                choices=[("required", "Required"), ("optional", "Optional"), ("off", "Off")],
                default="optional",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="hand_in",
            field=models.CharField(
                choices=[("file", "File upload"), ("link", "Link"), ("form", "Online form")],
                default="form",
                max_length=8,
            ),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="file_formats",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="max_file_mb",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="late_policy",
            field=models.CharField(
                choices=[
                    ("closed", "Closed at the deadline"),
                    ("accept_late", "Accept late, marked late"),
                ],
                default="closed",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="late_penalty_percent",
            field=models.PositiveSmallIntegerField(
                default=0, validators=[django.core.validators.MaxValueValidator(100)]
            ),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="counts_toward_ranking",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="ranking_points",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="score_mode",
            field=models.CharField(
                choices=[
                    ("normalized", "Normalized against the league's best"),
                    ("absolute", "Absolute points"),
                ],
                default="normalized",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="scoring",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="rescuedocumentconfig",
            name="order",
            field=models.PositiveIntegerField(default=0),
        ),
        # --- One config per (league, kind) instead of one per league ---
        migrations.AlterField(
            model_name="rescuedocumentconfig",
            name="league",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="document_configs",
                to="core.league",
            ),
        ),
        migrations.AlterModelOptions(
            name="rescuedocumentconfig", options={"ordering": ["order", "id"]}
        ),
        migrations.AddConstraint(
            model_name="rescuedocumentconfig",
            constraint=models.UniqueConstraint(
                fields=("league", "kind"), name="rescuedocumentconfig_one_per_kind"
            ),
        ),
        # --- RescueTeamDocument: one per (profile, config) ---
        migrations.AddField(
            model_name="rescueteamdocument",
            name="config",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="team_documents",
                to="rescue.rescuedocumentconfig",
            ),
        ),
        migrations.AddField(
            model_name="rescueteamdocument",
            name="submitted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="rescueteamdocument",
            name="late",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="rescuereviewblock",
            name="config",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="review_blocks",
                to="rescue.rescuedocumentconfig",
            ),
        ),
    ]
