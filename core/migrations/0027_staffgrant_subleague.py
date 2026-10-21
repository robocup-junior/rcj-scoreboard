from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0026_remove_editor_membership")]

    operations = [
        migrations.AddField(
            model_name="staffgrant",
            name="subleague",
            field=models.CharField(
                blank=True,
                help_text="Rescue sub-league group (core.roles.RESCUE_GROUPS); only without a league.",
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="staffgrant",
            name="league",
            field=models.ForeignKey(
                blank=True,
                help_text="Empty: every league of the role's sport (or of ``subleague``).",
                null=True,
                on_delete=models.deletion.CASCADE,
                related_name="staff_grants",
                to="core.league",
            ),
        ),
        migrations.RemoveConstraint(model_name="staffgrant", name="core_staffgrant_sport_uniq"),
        migrations.AddConstraint(
            model_name="staffgrant",
            constraint=models.UniqueConstraint(
                condition=models.Q(league__isnull=True),
                fields=("user", "tournament", "role", "subleague"),
                name="core_staffgrant_sport_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="staffgrant",
            constraint=models.CheckConstraint(
                condition=models.Q(league__isnull=True) | models.Q(subleague=""),
                name="core_staffgrant_league_or_subleague",
            ),
        ),
    ]
