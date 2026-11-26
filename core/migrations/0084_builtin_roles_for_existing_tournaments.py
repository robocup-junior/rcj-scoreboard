from django.db import migrations

from core.migration_audit import summary
from core.roles import ROLES


def add_builtin_roles(apps, schema_editor):
    """Give every tournament that 0083 left without roles the built-in ones a new tournament
    gets (``core.default_roles.start_role_list``): one role per permission set plus the soccer
    referee role, with every role that may be a default ticked (not a committee role, not the
    referee role)."""
    db = schema_editor.connection.alias
    Tournament = apps.get_model("core", "Tournament")
    Role = apps.get_model("core", "Role")
    for tournament in Tournament.objects.using(db).filter(roles__isnull=True):
        defaults = []
        for key, preset in ROLES.items():
            role = Role.objects.using(db).create(
                tournament=tournament,
                name=preset.display_label,
                sport=preset.sport,
                permission=key,
            )
            if not preset.committee:
                defaults.append(role)
        Role.objects.using(db).create(
            tournament=tournament, name="Referee", sport="soccer", is_referee=True
        )
        tournament.default_roles.set(defaults)
        summary(
            apps,
            tournament_id=tournament.pk,
            changes={"roles": ["none", f"{len(ROLES) + 1} built-in roles"]},
            note="The tournament got the built-in roles a new tournament starts with.",
            migration="core.0084_builtin_roles_for_existing_tournaments",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0083_people"),
    ]

    operations = [
        migrations.RunPython(add_builtin_roles, migrations.RunPython.noop),
    ]
