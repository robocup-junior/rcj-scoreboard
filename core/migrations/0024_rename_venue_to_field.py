import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Rename Venue -> Field in place (table, M2M table, constraint); no rows are rewritten."""

    dependencies = [
        ("core", "0023_shortlink"),
        # Every migration that still references core.Venue must be applied first.
        ("soccer", "0031_expand_inspection_profile_categories"),
    ]

    operations = [
        migrations.RenameModel("Venue", "Field"),
        migrations.RemoveConstraint(model_name="field", name="core_venue_tournament_name_uniq"),
        migrations.AddConstraint(
            model_name="field",
            constraint=models.UniqueConstraint(
                fields=["tournament", "name"], name="core_field_tournament_name_uniq"
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="tournament",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="fields",
                to="core.tournament",
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="leagues",
            field=models.ManyToManyField(
                blank=True,
                help_text="Leagues this field may host. Empty means any league.",
                related_name="fields",
                to="core.league",
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="name",
            field=models.CharField(
                help_text="Must contain a number, e.g. 'Field 1'.",
                max_length=120,
                validators=[
                    django.core.validators.RegexValidator(
                        "\\d", "Field name must contain a number."
                    )
                ],
            ),
        ),
        migrations.AlterField(
            model_name="field",
            name="short_name",
            field=models.CharField(
                help_text="Must contain a number, e.g. 'F1'.",
                max_length=20,
                validators=[
                    django.core.validators.RegexValidator(
                        "\\d", "Field short name must contain a number."
                    )
                ],
            ),
        ),
    ]
