"""Retire the tournament-wide EDITOR membership (#235 D-ACCESS-00-1, option C).

Each EDITOR becomes two grants: a sport-wide Rescue judge (no rights yet, only
tournament visibility) and a sport-wide soccer Scorekeeper. Rights an editor had
beyond that (rescue scoring, maps and schedules, team contacts, the inspection
desk) now come from their own roles and must be granted explicitly.
"""

from django.db import migrations, models

_EDITOR_ROLES = ("rescue.judge", "soccer.scorekeeper")


def editors_to_grants(apps, schema_editor):
    TournamentMembership = apps.get_model("core", "TournamentMembership")
    StaffGrant = apps.get_model("core", "StaffGrant")
    editors = TournamentMembership.objects.filter(role="editor")
    for membership in editors:
        for role in _EDITOR_ROLES:
            StaffGrant.objects.get_or_create(
                user_id=membership.user_id,
                tournament_id=membership.tournament_id,
                role=role,
            )
    editors.delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0025_staff_grant")]

    operations = [
        # One-way: there is no way to tell converted grants from granted ones afterwards.
        migrations.RunPython(editors_to_grants, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="tournamentmembership", name="core_tournamentmembership_role_valid"
        ),
        migrations.AlterField(
            model_name="tournamentmembership",
            name="role",
            field=models.CharField(choices=[("host", "Host")], max_length=10),
        ),
        migrations.AddConstraint(
            model_name="tournamentmembership",
            constraint=models.CheckConstraint(
                condition=models.Q(role="host"), name="core_tournamentmembership_role_valid"
            ),
        ),
    ]
