"""Volunteer wishes become one free-text field.

The ranked role wishes are written into ``preferences`` in rank order ("RL Judge,
Runner"), and the league type they implied (the first wished role with a league) is
stored on volunteers who had none, so nobody's place in the sorted list changes.
"""

import django.core.validators
from django.db import migrations, models

import core.models_volunteer


def wishes_to_text(apps, schema_editor):
    Volunteer = apps.get_model("core", "Volunteer")
    VolunteerRolePreference = apps.get_model("core", "VolunteerRolePreference")

    for volunteer in Volunteer.objects.filter(role_preferences__isnull=False).distinct():
        wishes = list(
            VolunteerRolePreference.objects.filter(volunteer=volunteer)
            .select_related("role__league")
            .order_by("rank", "id")
        )
        labels = [
            f"{w.role.league.abbrev} {w.role.name}" if w.role.league_id else w.role.name
            for w in wishes
        ]
        volunteer.preferences = ", ".join(labels)[:1000]
        fields = ["preferences"]
        if not volunteer.league_type:
            first = next((w for w in wishes if w.role.league_id), None)
            if first is not None:
                volunteer.league_type = first.role.league.league_type
                fields.append("league_type")
        volunteer.save(update_fields=fields)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_volunteer_manager"),
    ]

    operations = [
        migrations.AddField(
            model_name="volunteer",
            name="preferences",
            field=models.TextField(
                blank=True,
                default="",
                help_text="What they would like to do, in their words (e.g. 'Maze judge, else referee').",
                max_length=1000,
                validators=[django.core.validators.MaxLengthValidator(1000)],
            ),
        ),
        migrations.AlterField(
            model_name="volunteer",
            name="league_type",
            field=models.CharField(
                blank=True,
                choices=core.models_volunteer.league_type_choices,
                default="",
                help_text="The sport they help with; the volunteer list sorts and filters by it.",
                max_length=16,
            ),
        ),
        # One-way: a free-text wish cannot be told apart into roles again.
        migrations.RunPython(wishes_to_text, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="volunteerrolepreference",
            name="core_volrolepref_volunteer_role_uniq",
        ),
        migrations.RemoveConstraint(
            model_name="volunteerrolepreference",
            name="core_volrolepref_volunteer_rank_uniq",
        ),
        migrations.DeleteModel(name="VolunteerRolePreference"),
    ]
