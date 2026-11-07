"""Every team of a live tournament gets a portal link (new teams get one on creation)."""

import secrets
from collections import Counter

from django.db import migrations

from core.migration_audit import summary


def backfill(apps, schema_editor):
    Team = apps.get_model("core", "Team")
    Portal = apps.get_model("documents", "TeamPortal")
    missing = list(
        Team.objects.filter(league__tournament__is_archived=False, portal__isnull=True).values_list(
            "pk", "league__tournament_id"
        )
    )
    Portal.objects.bulk_create(
        [Portal(team_id=pk, access_token=secrets.token_urlsafe(32)) for pk, _ in missing]
    )
    for tournament_id, n in sorted(Counter(t for _, t in missing).items()):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"team portals": ["none", f"{n} team(s) got a portal link"]},
            note=f"Every team has a portal link: {n} team(s) got one.",
            migration="documents.0004_portal_for_every_team",
        )


class Migration(migrations.Migration):
    dependencies = [("documents", "0003_rename_audit_keys")]

    # Reverse keeps the portals: they are harmless and carry links already sent out.
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
