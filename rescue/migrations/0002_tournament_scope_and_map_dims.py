"""Fix for environments where ``rescue.0001_initial`` was already applied
with its pre-rewrite content (``RescueField`` stage-scoped, no
``RescueRound``, no ``RescueMap.width/length``).

Django tracks applied migrations by ``(app, name)`` only, not by file
content: an environment that ran ``migrate`` before this session's
``0001_initial.py`` was rewritten in place still has the *old* table shape,
even though the file on disk now describes the *new* one. This migration
brings any such environment's actual schema in line with current
``rescue.models`` without touching ``0001_initial``'s already-recorded
history. A fresh database (no migration history yet) applies the rewritten
``0001_initial`` directly and never needs this migration to do anything
beyond the CreateModel/AddField/AlterField no-ops Django resolves cleanly.
"""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def _backfill_field_tournament_from_stage(apps, schema_editor):
    RescueField = apps.get_model("rescue", "RescueField")
    for field in RescueField.objects.select_related("stage__league").all():
        field.tournament_id = field.stage.league.tournament_id
        field.save(update_fields=["tournament_id"])


def _noop_reverse(apps, schema_editor):
    pass


def _clear_stale_stageround_refs(apps, schema_editor):
    """``RescueRun.round`` is about to start pointing at ``rescue.RescueRound``
    instead of ``core.StageRound``. No current code path ever wrote a
    StageRound into that column (the schedule generator and CSV importer
    both only ever assign RescueRound instances), so any existing value
    predates this rewrite and cannot be a valid RescueRound id. Null it out
    rather than risk an FK violation when the constraint is repointed."""
    RescueRun = apps.get_model("rescue", "RescueRun")
    RescueRun.objects.exclude(round__isnull=True).update(round=None)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0020_league_type"),
        ("rescue", "0001_initial"),
    ]

    operations = [
        # --- RescueRound: new model, absent on environments that ran the
        # pre-rewrite 0001_initial. ---
        migrations.CreateModel(
            name="RescueRound",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=80)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="rescue_rounds",
                        to="core.tournament",
                    ),
                ),
            ],
            options={"ordering": ["tournament", "name"]},
        ),
        migrations.AddConstraint(
            model_name="rescueround",
            constraint=models.UniqueConstraint(
                fields=("tournament", "name"), name="rescue_round_tournament_name_uniq"
            ),
        ),
        # --- RescueField: stage-scoped -> tournament-scoped. ---
        migrations.RemoveConstraint(
            model_name="rescuefield",
            name="rescue_field_stage_name_uniq",
        ),
        migrations.AddField(
            model_name="rescuefield",
            name="tournament",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_fields",
                to="core.tournament",
                null=True,
            ),
        ),
        migrations.RunPython(_backfill_field_tournament_from_stage, _noop_reverse),
        migrations.AlterField(
            model_name="rescuefield",
            name="tournament",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_fields",
                to="core.tournament",
            ),
        ),
        migrations.RemoveField(
            model_name="rescuefield",
            name="stage",
        ),
        migrations.AddConstraint(
            model_name="rescuefield",
            constraint=models.UniqueConstraint(
                fields=("tournament", "name"), name="rescue_field_tournament_name_uniq"
            ),
        ),
        migrations.AlterModelOptions(
            name="rescuefield",
            options={"ordering": ["tournament", "name"]},
        ),
        # --- RescueMap: add editor dimension columns + updated_at. ---
        migrations.AddField(
            model_name="rescuemap",
            name="width",
            field=models.PositiveSmallIntegerField(
                default=4, validators=[django.core.validators.MinValueValidator(1)]
            ),
        ),
        migrations.AddField(
            model_name="rescuemap",
            name="length",
            field=models.PositiveSmallIntegerField(
                default=4, validators=[django.core.validators.MinValueValidator(1)]
            ),
        ),
        migrations.AddField(
            model_name="rescuemap",
            name="updated_at",
            field=models.DateTimeField(auto_now=True),
        ),
        # --- RescueRun.round: core.StageRound -> rescue.RescueRound. ---
        migrations.RunPython(_clear_stale_stageround_refs, _noop_reverse),
        migrations.AlterField(
            model_name="rescuerun",
            name="round",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="runs",
                to="rescue.rescueround",
            ),
        ),
    ]
