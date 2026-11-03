"""A receiving stage stores which places of its source it takes (replaces num_qualifiers)."""

import django.core.validators
from django.db import migrations, models
from django.db.models import F


def cut_to_receivers(apps, schema_editor):
    """The source's ``num_qualifiers`` N becomes "places 1-N" on every stage it feeds."""
    Config = apps.get_model("soccer", "SoccerStageConfig")
    for source in Config.objects.filter(num_qualifiers__isnull=False):
        Config.objects.filter(seed_source_stage_id=source.stage_id).update(
            takes_from_place=1, takes_to_place=source.num_qualifiers
        )


def receivers_to_cut(apps, schema_editor):
    Config = apps.get_model("soccer", "SoccerStageConfig")
    for receiver in Config.objects.filter(
        seed_source_stage__isnull=False, takes_from_place=1, takes_to_place__isnull=False
    ).order_by("stage__order"):
        Config.objects.filter(
            stage_id=receiver.seed_source_stage_id, num_qualifiers__isnull=True
        ).update(num_qualifiers=receiver.takes_to_place)


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0046_merge_rest_strategies_importance_override"),
        # Also joins the knockout_format branch from collected, which the #378 stack has not
        # merged yet (renumbered at the final merge).
        ("soccer", "0044_soccerstageconfig_knockout_format"),
    ]

    operations = [
        migrations.AddField(
            model_name="soccerstageconfig",
            name="takes_from_place",
            field=models.PositiveIntegerField(
                default=1,
                help_text="First place of the source standings this stage takes.",
                validators=[django.core.validators.MinValueValidator(1)],
            ),
        ),
        migrations.AddField(
            model_name="soccerstageconfig",
            name="takes_to_place",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                help_text="Last place it takes; empty takes every team from the first place on.",
                validators=[django.core.validators.MinValueValidator(1)],
            ),
        ),
        migrations.RunPython(cut_to_receivers, receivers_to_cut),
        migrations.RemoveConstraint(
            model_name="soccerstageconfig", name="soccer_stageconfig_num_qualifiers_positive"
        ),
        migrations.RemoveField(model_name="soccerstageconfig", name="num_qualifiers"),
        migrations.AddConstraint(
            model_name="soccerstageconfig",
            constraint=models.CheckConstraint(
                condition=models.Q(takes_from_place__gte=1)
                & (
                    models.Q(takes_to_place__isnull=True)
                    | models.Q(takes_to_place__gte=F("takes_from_place"))
                ),
                name="soccer_stageconfig_takes_places_valid",
            ),
        ),
    ]
