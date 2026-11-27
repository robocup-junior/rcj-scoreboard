"""Data step for the match publication model (2026-11-03).

Soccer matches in stages that were OPEN or COMPLETE become published; those in DRAFT stages
stay internal. ``Stage.status`` itself stays (Rescue still reads it); Soccer stops reading it.
One UPDATE with a subquery, so it applies the same on main's large tables.
"""

from collections import Counter

from django.db import migrations
from django.utils import timezone

from core.activity.migration_audit import summary


def publish_matches_of_open_stages(apps, schema_editor):
    Match = apps.get_model("soccer", "Match")
    Stage = apps.get_model("core", "Stage")
    open_stages = Stage.objects.exclude(status="draft").values("pk")
    rows = Match.objects.filter(stage_id__in=open_stages, visibility="internal")
    # Counted per tournament first: ``update()`` bypasses the audit layer, so each tournament
    # gets one summary entry instead (B2).
    counts = Counter(rows.values_list("stage__league__tournament_id", flat=True))
    rows.update(visibility="published", published_at=timezone.now())
    for tournament_id, count in sorted(counts.items()):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"match visibility": [f"{count} internal", f"{count} published"]},
            note=f"{count} match(es) of stages that were already open were published.",
            migration="soccer.0062_publish_matches_of_open_stages",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0060_publishing_team_event_visibility"),
        ("soccer", "0061_match_visibility"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        # Forward-only: unpublishing everything on a reverse would hide real schedules.
        migrations.RunPython(publish_matches_of_open_stages, migrations.RunPython.noop),
    ]
