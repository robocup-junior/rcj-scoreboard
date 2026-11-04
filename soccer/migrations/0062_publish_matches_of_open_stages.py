"""Data step for the match publication model (2026-11-03).

Soccer matches in stages that were OPEN or COMPLETE become published; those in DRAFT stages
stay internal. ``Stage.status`` itself stays (Rescue still reads it); Soccer stops reading it.
One UPDATE with a subquery, so it applies the same on main's large tables.
"""

from django.db import migrations
from django.utils import timezone


def publish_matches_of_open_stages(apps, schema_editor):
    Match = apps.get_model("soccer", "Match")
    Stage = apps.get_model("core", "Stage")
    open_stages = Stage.objects.exclude(status="draft").values("pk")
    Match.objects.filter(stage_id__in=open_stages, visibility="internal").update(
        visibility="published", published_at=timezone.now()
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0060_publishing_team_event_visibility"),
        ("soccer", "0061_match_visibility"),
    ]

    operations = [
        # Forward-only: unpublishing everything on a reverse would hide real schedules.
        migrations.RunPython(publish_matches_of_open_stages, migrations.RunPython.noop),
    ]
