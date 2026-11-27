import secrets

from django.db import migrations, models

import core.models


def backfill(apps, schema_editor):
    """Every team gets a portal token. A team that already has a Rescue profile keeps the token
    of that link: rescue 0016, which runs next and removes the old column, copies it over.
    Plain updates on the historical models write no audit entries, and the token is a masked
    secret anyway: one entry per tournament says that every team has its portal link now."""
    Team = apps.get_model("core", "Team")
    Tournament = apps.get_model("core", "Tournament")
    for team_id in Team.objects.filter(portal_token__isnull=True).values_list("pk", flat=True):
        Team.objects.filter(pk=team_id).update(portal_token=secrets.token_urlsafe(32))
    from core.activity import migration_audit

    for tournament_id in Tournament.objects.values_list("pk", flat=True):
        count = Team.objects.filter(league__tournament_id=tournament_id).count()
        if count:
            migration_audit.summary(
                apps,
                tournament_id=tournament_id,
                changes={"team_portal_links": ["", f"{count} team portal links in place"]},
                note=f"{count} team portal links in place (kept where a team had one)",
                migration="core.0064_team_portal_token",
            )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0063_volunteer_disciplines"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="team",
            name="portal_token",
            field=models.CharField(max_length=43, null=True, editable=False),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="team",
            name="portal_token",
            field=models.CharField(
                default=core.models.new_portal_token, editable=False, max_length=43, unique=True
            ),
        ),
    ]
