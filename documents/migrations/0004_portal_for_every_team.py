"""Every team of a live tournament gets a portal link (new teams get one on creation)."""

import secrets

from django.db import migrations


def backfill(apps, schema_editor):
    Team = apps.get_model("core", "Team")
    Portal = apps.get_model("documents", "TeamPortal")
    missing = Team.objects.filter(
        league__tournament__is_archived=False, portal__isnull=True
    ).values_list("pk", flat=True)
    Portal.objects.bulk_create(
        [Portal(team_id=pk, access_token=secrets.token_urlsafe(32)) for pk in missing]
    )


class Migration(migrations.Migration):
    dependencies = [("documents", "0003_rename_audit_keys")]

    # Reverse keeps the portals: they are harmless and carry links already sent out.
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
