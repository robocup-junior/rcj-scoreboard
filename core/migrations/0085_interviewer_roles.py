from django.db import migrations

from core.activity.migration_audit import summary

#: The interviewer roles ``core.roles.ROLES`` gained, frozen: (key, name, sport).
ROLES = (
    ("rescue.interviewer", "Rescue: Interviewer", "rescue"),
    ("soccer.interviewer", "Soccer: Interviewer", "soccer"),
)


def add_interviewer_roles(apps, schema_editor):
    """Give every tournament the interviewer roles a new tournament gets, as default roles like
    the other non-committee ones (0084's rule: a host who narrowed the list would have excluded
    them, and the list is the host's own to narrow again)."""
    db = schema_editor.connection.alias
    Tournament = apps.get_model("core", "Tournament")
    Role = apps.get_model("core", "Role")
    for tournament in Tournament.objects.using(db).all():
        added = []
        for key, name, sport in ROLES:
            roles = Role.objects.using(db).filter(tournament=tournament)
            if roles.filter(permission=key).exists() or roles.filter(name=name).exists():
                continue
            role = roles.create(tournament=tournament, name=name, sport=sport, permission=key)
            tournament.default_roles.add(role)
            added.append(name)
        if added:
            summary(
                apps,
                tournament_id=tournament.pk,
                changes={"roles": ["none", ", ".join(added)]},
                note="The tournament got the Interviewer roles and gives them by default.",
                migration="core.0085_interviewer_roles",
            )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0084_builtin_roles_for_existing_tournaments"),
    ]

    operations = [
        migrations.RunPython(add_interviewer_roles, migrations.RunPython.noop),
    ]
