"""``VolunteerRole`` becomes ``Role`` and ``VolunteerAssignment`` becomes ``RoleAssignment``.

Renames keep the rows; a role gains ``sport`` (filled from its league by ``0080``),
``permission`` and ``is_referee``; an assignment gains ``granted_by``.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0078_delete_volunteerrequest"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="volunteerassignment", name="core_volunteerassignment_uniq"
        ),
        migrations.RemoveConstraint(
            model_name="volunteerrole", name="core_volunteerrole_league_name_uniq"
        ),
        migrations.RemoveConstraint(
            model_name="volunteerrole", name="core_volunteerrole_general_name_uniq"
        ),
        migrations.RenameModel(old_name="VolunteerRole", new_name="Role"),
        migrations.RenameModel(old_name="VolunteerAssignment", new_name="RoleAssignment"),
        migrations.AlterField(
            model_name="role",
            name="tournament",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="roles",
                to="core.tournament",
            ),
        ),
        migrations.AlterField(
            model_name="role",
            name="league",
            field=models.ForeignKey(
                blank=True,
                help_text="Leave empty for a general role that belongs to no league.",
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="roles",
                to="core.league",
            ),
        ),
        migrations.AddField(
            model_name="role",
            name="sport",
            field=models.CharField(
                blank=True,
                choices=[("soccer", "Soccer"), ("rescue", "Rescue"), ("onstage", "OnStage")],
                help_text="Empty for a role of no sport. A league role takes its league's sport.",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="role",
            name="permission",
            field=models.CharField(
                blank=True,
                help_text="Empty, or the key of the fixed permission set this role holds.",
                max_length=40,
            ),
        ),
        migrations.AddField(
            model_name="role",
            name="is_referee",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="roleassignment",
            name="granted_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="role",
            constraint=models.UniqueConstraint(
                condition=models.Q(("league__isnull", False)),
                fields=("tournament", "league", "name"),
                name="core_role_league_name_uniq",
                violation_error_message="This league already has a role with that name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="role",
            constraint=models.UniqueConstraint(
                condition=models.Q(("league__isnull", True)),
                fields=("tournament", "name"),
                name="core_role_general_name_uniq",
                violation_error_message="There is already a general role with that name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="roleassignment",
            constraint=models.UniqueConstraint(
                fields=("person", "role"), name="core_roleassignment_uniq"
            ),
        ),
    ]
