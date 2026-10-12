"""Volunteers rank roles instead of picking leagues.

The league family moves onto the volunteer (blank = derived from the first preferred
role); a host's earlier sub-league placement is kept as an override of its family.
"""

import django.core.validators
from django.db import migrations, models

import core.models_volunteer


def forwards(apps, schema_editor):
    Volunteer = apps.get_model("core", "Volunteer")
    VolunteerRolePreference = apps.get_model("core", "VolunteerRolePreference")

    for volunteer in Volunteer.objects.filter(assigned_league__isnull=False).select_related(
        "assigned_league"
    ):
        volunteer.league_type = volunteer.assigned_league.league_type
        volunteer.save(update_fields=["league_type"])

    # Wishes were unranked; creation order is the only order they ever had.
    rank_by_volunteer: dict[int, int] = {}
    prefs = list(VolunteerRolePreference.objects.order_by("volunteer_id", "id"))
    for pref in prefs:
        pref.rank = rank_by_volunteer[pref.volunteer_id] = (
            rank_by_volunteer.get(pref.volunteer_id, 0) + 1
        )
    VolunteerRolePreference.objects.bulk_update(prefs, ["rank"])


def backwards(apps, schema_editor):
    """``assigned_league`` and league wishes cannot be rebuilt; the new columns just go."""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_volunteer_manager"),
    ]

    operations = [
        migrations.AddField(
            model_name="volunteer",
            name="league_type",
            field=models.CharField(
                blank=True,
                choices=core.models_volunteer.league_type_choices,
                default="",
                help_text=(
                    "Leave on Auto to follow the league of the first preferred role that "
                    "has one; pick a type to override it."
                ),
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="volunteerrolepreference",
            name="rank",
            field=models.PositiveSmallIntegerField(null=True),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name="volunteerrolepreference",
            name="rank",
            field=models.PositiveSmallIntegerField(
                help_text="1 = first choice.",
                validators=[django.core.validators.MinValueValidator(1)],
            ),
        ),
        migrations.AlterModelOptions(
            name="volunteerrolepreference",
            options={"ordering": ["rank", "id"]},
        ),
        migrations.AddConstraint(
            model_name="volunteerrolepreference",
            constraint=models.UniqueConstraint(
                fields=("volunteer", "rank"), name="core_volrolepref_volunteer_rank_uniq"
            ),
        ),
        migrations.AddConstraint(
            model_name="volunteer",
            constraint=models.CheckConstraint(
                condition=models.Q(league_type__in=["", "soccer", "rescue", "onstage"]),
                name="core_volunteer_league_type_valid",
            ),
        ),
        migrations.RemoveField(
            model_name="volunteer",
            name="assigned_league",
        ),
        migrations.DeleteModel(
            name="VolunteerLeaguePreference",
        ),
    ]
