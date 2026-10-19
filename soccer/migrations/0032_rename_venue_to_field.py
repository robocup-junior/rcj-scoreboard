import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Follow core.Venue -> core.Field: availability table, FK columns, indexes, constraint."""

    dependencies = [
        ("core", "0024_rename_venue_to_field"),
        ("soccer", "0031_expand_inspection_profile_categories"),
    ]

    operations = [
        migrations.RemoveIndex(model_name="venueavailability", name="soccer_venueavail_venue_date"),
        migrations.RemoveIndex(model_name="match", name="soccer_match_venue_start_idx"),
        migrations.RemoveConstraint(
            model_name="venueavailability", name="soccer_venueavailability_ends_after_start"
        ),
        migrations.RenameModel("VenueAvailability", "FieldAvailability"),
        migrations.RenameField(model_name="fieldavailability", old_name="venue", new_name="field"),
        migrations.RenameField(model_name="match", old_name="venue", new_name="field"),
        migrations.AlterModelOptions(
            name="fieldavailability",
            options={
                "ordering": ["field", "date", "starts_at", "id"],
                "verbose_name_plural": "field availability",
            },
        ),
        # State-only: the columns already point at core_field after the renames above.
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="fieldavailability",
                    name="field",
                    field=models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="availability",
                        to="core.field",
                    ),
                ),
                migrations.AlterField(
                    model_name="match",
                    name="field",
                    field=models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="matches",
                        to="core.field",
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="fieldavailability",
            index=models.Index(fields=["field", "date"], name="soccer_fieldavail_field_date"),
        ),
        migrations.AddIndex(
            model_name="match",
            index=models.Index(
                fields=["field", "scheduled_start"], name="soccer_match_field_start_idx"
            ),
        ),
        migrations.AddConstraint(
            model_name="fieldavailability",
            constraint=models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_fieldavailability_ends_after_start",
            ),
        ),
    ]
