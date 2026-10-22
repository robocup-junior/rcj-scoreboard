"""Referees come from volunteers: link each existing referee to one.

Every referee gets a volunteer: the one already linked to the same login account (or
using its email), else a new soccer volunteer with the referee's name. Being an active
referee linked to a volunteer is what holding the built-in Referee role means.
"""

import django.db.models.deletion
from django.db import migrations, models


def _volunteer_for(Volunteer, referee):
    volunteers = Volunteer.objects.filter(tournament_id=referee.tournament_id)
    user = referee.user
    if user is not None:
        found = volunteers.filter(user=user).first()
        if found is None and user.email:
            found = volunteers.filter(email__iexact=user.email, user__isnull=True).first()
            if found is not None:
                found.user = user
                found.save(update_fields=["user"])
        if found is not None:
            return found
    email = (user.email or "").lower() if user is not None else ""
    if email and volunteers.filter(email=email).exists():
        email = ""  # held by another volunteer with a different account
    return Volunteer.objects.create(
        tournament_id=referee.tournament_id,
        first_name=referee.first_name,
        last_name=referee.last_name,
        email=email,
        user=user,
        league_type="soccer",
    )


def referees_to_volunteers(apps, schema_editor):
    Referee = apps.get_model("soccer", "Referee")
    Volunteer = apps.get_model("core", "Volunteer")

    for referee in Referee.objects.filter(volunteer__isnull=True).select_related("user"):
        volunteer = _volunteer_for(Volunteer, referee)
        if Referee.objects.filter(volunteer=volunteer).exists():
            volunteer = Volunteer.objects.create(
                tournament_id=referee.tournament_id,
                first_name=referee.first_name,
                last_name=referee.last_name,
                league_type="soccer",
            )
        referee.volunteer = volunteer
        referee.save(update_fields=["volunteer"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0028_volunteer_preferences_text"),
        ("soccer", "0032_rename_venue_to_field"),
    ]

    operations = [
        migrations.AddField(
            model_name="referee",
            name="volunteer",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="referee",
                to="core.volunteer",
            ),
        ),
        # One-way: the volunteers it creates are ordinary volunteers afterwards.
        migrations.RunPython(referees_to_volunteers, migrations.RunPython.noop),
    ]
